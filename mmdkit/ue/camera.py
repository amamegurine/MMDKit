# mmdkit/ue/camera.py — MMD 镜头 VMD → Level Sequence（相机交替 + Camera Cuts）、角色动画轨、音频
# 要点：
#   - 不删除序列里的「全部」绑定和轨道（那样会清空整个序列）；只重建本模块管理的相机、Camera Cuts、音频
#   - 角色用 actors.character 明确定位；动画用 ue.animation 明确指定（不取文件夹里第一个匹配骨架的动画，可能拿错）
#   - 坐标轴：camera.axis 明确给出；或提供 camera.calibration（若干 MMD 帧的头骨位置）让脚本自动选轴
#   - 分两段：plan()（只读：读 VMD、算镜头、定位角色/序列/动画/音频/旧相机，Dry Run 也完整执行）
#             apply()（只有计划阶段没有错误时才执行写入）
#   - VMD 帧 → 序列帧用有理数换算（timeline.py）；音频按 timing.audio_offset_frames 放置
#   - 生命周期（lifecycle.py）：已有的同名相机原地复用，绑定身份不变；新轨道写完后才删旧轨道；失败按反序清理本轮新建内容
import math
import os

import unreal

from ..timeline import vmd_to_seq_frame, seq_to_vmd_time, check_shots, audio_section
from ..vmd import read_camera, scaled_shots, report_suspect_cuts, camera_pose, anchor_point, anchor_pose, AxisMap
from ..ledger import Ledger
from .base import load_managed_world_partition_actors, EAS, EAL, AT, LSE, find_actor, find_binding, bindings_for_actor, ensure_writable, save_current_level, ticks_per_frame
from .lifecycle import reuse_or_spawn, ensure_binding, replace_tracks, replace_sections, destroy_managed_actor, refresh_sequencer

LIN = unreal.MovieSceneKeyInterpolation.LINEAR
CON = unreal.MovieSceneKeyInterpolation.CONSTANT
FOLDER = "MMDKit/Cameras"


def _axes(cfg):
    a = cfg.get("camera.axis", {}) or {}
    return AxisMap(scale=float(cfg.get("camera.mmd_scale_cm", 8.0)), origin=tuple(cfg.get("camera.origin", [0.0, 0.0, 0.0])),
                   ix=int(a.get("ix", 0)), sx=float(a.get("sx", 1.0)), iy=int(a.get("iy", 2)), sy=float(a.get("sy", -1.0)),
                   roll_sign=float(a.get("roll_sign", 1.0)))


def _eval_bone(seq, smc, f, bone):
    LSE.set_global_position(unreal.MovieSceneSequencePlaybackParams(frame=unreal.FrameTime(unreal.FrameNumber(f)),
                            position_type=unreal.MovieScenePositionType.FRAME, update_method=unreal.UpdatePositionMethod.JUMP))
    LSE.force_update()
    v = smc.get_socket_location(bone); return (v.x, v.y, v.z)


def actor_anchor(actor):
    t = actor.get_actor_transform()
    p, r, s = t.translation, t.rotation.rotator(), t.scale3d
    return ((p.x, p.y, p.z), (r.pitch, r.yaw, r.roll), (s.x, s.y, s.z))


def anchored_pose(keys, frame, axes, sensor_h, anchor):
    position, rotation, focal = camera_pose(keys, frame, axes, sensor_h)
    position, rotation = anchor_pose(position, rotation, anchor)
    return position, rotation, focal


def binding_id(seq, binding):
    """给同一序列里的轨道生成可持久化绑定 ID；兼容 UE 5.1～5.8。"""
    try:
        return seq.get_portable_binding_id(seq, binding)
    except Exception:
        pass
    try:
        return unreal.MovieSceneSequenceExtensions.get_portable_binding_id(seq, seq, binding)
    except Exception:
        pass
    bid = unreal.MovieSceneObjectBindingID()
    bid.set_editor_property("guid", binding.get_id())
    return bid


def calibrate(cfg, seq, char, axes, anchor, report):
    """camera.calibration 的帧号是 MMD（VMD）帧；在序列里按换算后的帧求值"""
    pts = cfg.get("camera.calibration", []) or []
    if not pts:
        report.info(f"坐标轴：使用配置 ix={axes.ix} sx={axes.sx} iy={axes.iy} sy={axes.sy}（未提供 calibration）")
        return axes
    fps, vmd_fps = cfg.require("timing.fps"), cfg.get("camera.vmd_fps", 30)
    bone = cfg.require("bones.head"); smc = char.skeletal_mesh_component
    LSE.open_level_sequence(seq)
    sf = {int(f): vmd_to_seq_frame(int(f), fps, vmd_fps) for f, _ in pts}
    _eval_bone(seq, smc, sf[int(pts[0][0])], bone)
    meas = {int(f): _eval_bone(seq, smc, sf[int(f)], bone) for f, _ in pts}
    spread = max(math.dist(a, b) for a in meas.values() for b in meas.values())
    if spread < 5.0:   # 经验：跳帧后骨骼没动 = 序列没有刷新，此时校准结果没有意义
        report.error(f"坐标轴校准失败：{len(meas)} 个帧的头骨位置几乎相同（{spread:.1f} cm），序列没有刷新或角色没有动画")
        return axes
    best = None
    for ix, iy in ((0, 2), (2, 0)):
        for sx in (1.0, -1.0):
            for sy in (1.0, -1.0):
                axes.ix, axes.iy, axes.sx, axes.sy = ix, iy, sx, sy
                err = sum(math.dist(anchor_point(axes.point(tuple(p)), anchor), meas[int(f)]) for f, p in pts) / len(pts)
                if best is None or err < best[0]:
                    best = (err, ix, iy, sx, sy)
    axes.ix, axes.iy, axes.sx, axes.sy = best[1:]
    (report.warn if best[0] > 30 else report.info)(f"坐标轴校准：ix={axes.ix} sx={axes.sx} iy={axes.iy} sy={axes.sy}，头骨平均误差 {best[0]:.1f} cm")
    return axes


def _char_binding(seq, char, report):
    if not any(str(x.get_display_name()) == char.get_actor_label() for x in seq.get_bindings()):
        return None
    return find_binding(seq, char, report, "角色")


def inspect_animation(cfg, seq, char, report):
    """只读：角色是否已有动画轨；没有时 ue.animation 是否可用。返回 dict(existing, anim)"""
    b = _char_binding(seq, char, report) if seq else None
    if b and any(isinstance(t, unreal.MovieSceneSkeletalAnimationTrack) for t in b.get_tracks()):
        report.info("角色已有动画轨，不改动")
        return dict(existing=True, anim=None)
    path = cfg.get("ue.animation")
    if not path:
        report.error("角色没有动画轨，且 ue.animation 没指定"); return dict(existing=False, anim=None)
    anim = unreal.load_asset(path)
    if not isinstance(anim, unreal.AnimSequence):
        report.error(f"ue.animation = {path} 不是 AnimSequence"); return dict(existing=False, anim=None)
    return dict(existing=False, anim=anim)


def setup_animation(cfg, seq, char, anim, report, led):
    """建角色动画轨（hold_last_frame：动画播完定格在最后一帧）"""
    fps = cfg.require("timing.fps"); fr = cfg.require("timing.frame_range")
    L = int(round(anim.get_play_length() * fps)); tpf = ticks_per_frame(seq)
    b = ensure_binding(led, seq, char, report, "角色")
    report.action(f"建角色动画轨 {anim.get_name()}")
    trk = b.add_track(unreal.MovieSceneSkeletalAnimationTrack)
    led.created("角色动画轨", lambda: b.remove_track(trk))
    s1 = trk.add_section(); s1.set_range(fr[0], min(fr[0] + L, fr[1]))
    pr = s1.get_editor_property("params"); pr.set_editor_property("animation", anim)
    pr.set_editor_property("play_rate", unreal.MovieSceneTimeWarpVariant(fixed_play_rate=1.0)); s1.set_editor_property("params", pr)
    if fr[0] + L < fr[1] and cfg.get("camera.hold_last_frame", True):
        s2 = trk.add_section(); s2.set_range(fr[0] + L, fr[1])
        p2 = s2.get_editor_property("params"); p2.set_editor_property("animation", anim)
        p2.set_editor_property("play_rate", unreal.MovieSceneTimeWarpVariant(fixed_play_rate=1.0))
        p2.set_editor_property("start_frame_offset", unreal.FrameNumber(int((anim.get_play_length() - 1.0 / fps) * fps * tpf)))
        s2.set_editor_property("params", p2)
    report.info(f"角色动画：{anim.get_name()}（{L} 帧）")


def _sound_duration(snd):
    for get in (lambda: snd.get_editor_property("duration"), lambda: snd.duration):
        try:
            d = float(get())
            if d > 0: return d
        except Exception:
            pass
    return None


def plan(cfg, report):
    """只读计划。Dry Run 与正式执行都完整跑一遍；有错误时 apply 不会执行"""
    p = {}
    load_managed_world_partition_actors(cfg, report)
    vmd = cfg.require("paths.camera_vmd")
    try:
        keys, nonlinear = read_camera(vmd, report)
    except (OSError, ValueError) as e:
        report.error(f"读不到镜头 VMD：{e}"); return None
    fps = cfg.require("timing.fps")
    vmd_fps = cfg.get("camera.vmd_fps", 30)
    merged = []
    shots = scaled_shots(keys, fps, vmd_fps, remove=cfg.get("camera.cuts_removed", []) or [], merged_out=merged)
    if merged:
        report.error_many(f"{fps}fps 下两个切点落在同一帧（镜头短于 1 个序列帧）", [f"VMD {c} → 序列 {f}" for c, f in merged],
                          "提高 timing.fps，或把这些切点写进 camera.cuts_removed", level="warn")
    report_suspect_cuts(keys, report, cfg.get("camera.cuts_removed", []) or [])
    report.error_many("镜头区间异常", check_shots(shots))
    labels = cfg.get("actors.cameras", []) or []
    report.info(f"镜头时间：VMD {vmd_fps}fps → Sequencer {fps}fps，帧 0～{shots[-1][1]}")
    report.info(f"镜头：{len(shots)} 段；相机 {labels}（{'交替' if cfg.get('camera.alternate_cameras', True) else '单机'}）")
    if not labels:
        report.error("actors.cameras 为空")
    if len(set(labels)) != len(labels):
        report.error(f"actors.cameras 有重复：{labels}")
    fr = cfg.require("timing.frame_range")
    if fr[0] > 0 or fr[1] < shots[-1][1] + 1:
        report.error(f"timing.frame_range={fr} 没有覆盖镜头 0～{shots[-1][1]}（半开区间，止至少应为 {shots[-1][1] + 1}）")
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor)
    if char is None:
        return None
    anchor = actor_anchor(char)
    report.info(f"角色锚点：位置 {tuple(round(x, 3) for x in anchor[0])}，旋转 {tuple(round(x, 3) for x in anchor[1])}，缩放 {tuple(round(x, 4) for x in anchor[2])}")
    sp = cfg.require("ue.sequence")
    seq = unreal.load_asset(sp) if EAL.does_asset_exist(sp) else None
    if EAL.does_asset_exist(sp) and not isinstance(seq, unreal.LevelSequence):
        report.error(f"{sp} 存在但不是 LevelSequence"); seq = None
    if seq is None:
        report.plan(f"创建序列 {sp}")
    anim = inspect_animation(cfg, seq, char, report)
    if not anim["existing"] and anim["anim"]:
        report.plan(f"给角色建动画轨：{anim['anim'].get_name()}")
    # 受管相机：同名且类型正确 → 原地复用；同名但类型错误 → 报错（不删除）
    existing, by_label = {}, {}
    for a in EAS.get_all_level_actors():
        if a.get_actor_label() in labels:
            by_label.setdefault(a.get_actor_label(), []).append(a)
    for label in labels:
        hits = by_label.get(label, [])
        bad = [a for a in hits if not isinstance(a, unreal.CineCameraActor)]
        if bad:
            report.error(f"场景里已有同名但不是相机的对象 {label}（{type(bad[0]).__name__}），改名后再运行（不会自动删除）")
        elif len(hits) > 1:
            report.error(f"相机 {label}：场景里有 {len(hits)} 个同名相机，请删掉多余的（不会自动删除）")
        elif hits:
            existing[label] = hits[0]
            if seq is not None and len(bindings_for_actor(seq, hits[0])) > 1:
                report.error(f"相机 {label}：序列里有多个绑定，请先清理（不会自动删除）")
    stale = [a for a in EAS.get_all_level_actors() if isinstance(a, unreal.CineCameraActor)
             and str(a.get_folder_path()).startswith(FOLDER) and a.get_actor_label() not in labels]
    if existing:
        report.plan(f"原地复用相机 {sorted(existing)}，替换它们的镜头轨道（新轨道写完后才删旧轨道）")
    if stale:
        report.plan(f"全部成功后删除不再使用的受管相机 {[a.get_actor_label() for a in stale]}")
    new = [l for l in labels if l not in existing]
    if new:
        report.plan(f"新建相机 {new}")
    report.plan(f"写入 {shots[-1][1] + 1} 帧逐帧镜头关键帧与 {len(shots)} 段 Camera Cuts（替换旧 Camera Cuts 段）")
    # 音频
    audio = cfg.get("paths.audio")
    offset = cfg.get("timing.audio_offset_frames", 0) or 0
    p["audio"] = None
    if audio:
        if not os.path.exists(audio):
            report.error(f"paths.audio 文件不存在：{audio}")
        else:
            dest = sp.rsplit("/", 1)[0] + "/audio"
            name = os.path.splitext(os.path.basename(audio))[0]
            old_snd = unreal.load_asset(f"{dest}/{name}") if EAL.does_asset_exist(f"{dest}/{name}") else None
            dur = _sound_duration(old_snd) if old_snd else None
            rng = audio_section(offset, dur, fps, fr)
            if rng is None:
                report.error(f"timing.audio_offset_frames = {offset}：音频完全落在播放范围 {fr} 之外")
            else:
                report.info(f"音频：文件第 0 秒对齐序列第 {fr[0] + offset} 帧 → Section [{rng[0]}, {rng[1]})"
                            + (f"，跳过文件开头 {rng[2]} 帧" if rng[2] else "") + ("" if dur else "（时长在导入后确定）"))
                report.plan(f"导入音频 {os.path.basename(audio)} → {dest}，放到音频轨")
                p["audio"] = dict(path=audio, dest=dest, offset=offset)
    p.update(keys=keys, shots=shots, labels=labels, fr=fr, fps=fps, vmd_fps=vmd_fps, char=char, anchor=anchor,
             seq=seq, seq_path=sp, anim=anim, existing=existing, stale_labels=[a.get_actor_label() for a in stale])
    # 校准需要已有动画；动画轨要新建时，校准推迟到 apply（只读求值）
    p["axes"] = None
    if seq is not None and anim["existing"]:
        p["axes"] = calibrate(cfg, seq, char, _axes(cfg), anchor, report)
    elif cfg.get("camera.calibration"):
        report.info("坐标轴校准：动画轨将在执行阶段新建，校准随后进行")
    return p


def _is_float(prop):
    return lambda t: isinstance(t, unreal.MovieSceneFloatTrack) and str(t.get_property_name()) == prop


def apply(cfg, p, report):
    ensure_writable(cfg, report)
    keys, shots, labels, fr, fps, char, anchor = (p[k] for k in ("keys", "shots", "labels", "fr", "fps", "char", "anchor"))
    seq, sp, vmd_fps = p["seq"], p["seq_path"], p["vmd_fps"]
    sensor = cfg.get("camera.sensor_mm", [23.76, 13.365])
    focus_rule = cfg.get("post.focus.aperture_rule", [[0, 16.0]], "style")
    with Ledger(report, "镜头导入") as L:
        if seq is None:
            folder, name = sp.rsplit("/", 1)
            report.action(f"创建序列 {sp}"); seq = AT.create_asset(name, folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
            L.created(f"序列 {sp}", lambda: EAL.delete_asset(sp))
        report.touch(seq)
        seq.set_display_rate(unreal.FrameRate(fps, 1)); seq.set_playback_start(fr[0]); seq.set_playback_end(fr[1])
        if not p["anim"]["existing"]:
            setup_animation(cfg, seq, char, p["anim"]["anim"], report, L)
        axes = p["axes"] or calibrate(cfg, seq, char, _axes(cfg), anchor, report)
        report.raise_if_errors("镜头导入（校准）")
        cams = []
        for label in labels:
            loc, rot, _ = anchored_pose(keys, 0, axes, sensor[1], anchor)
            cam, _new = reuse_or_spawn(L, seq, p["existing"].get(label),
                                       lambda: EAS.spawn_actor_from_class(unreal.CineCameraActor, unreal.Vector(*loc), unreal.Rotator(*rot)),
                                       label, "相机", report, FOLDER)
            cc = cam.get_cine_camera_component()
            fb = cc.get_editor_property("filmback"); fb.set_editor_property("sensor_width", sensor[0]); fb.set_editor_property("sensor_height", sensor[1])
            cc.set_editor_property("filmback", fb)
            fs = cc.get_editor_property("focus_settings"); fs.set_editor_property("focus_method", unreal.CameraFocusMethod.MANUAL)
            cc.set_editor_property("focus_settings", fs)
            b = ensure_binding(L, seq, cam, report, f"相机 {label}")
            if b is None:
                report.raise_if_errors("镜头导入（相机绑定）")
            tt = replace_tracks(L, b, lambda t: isinstance(t, unreal.MovieScene3DTransformTrack),
                                lambda: b.add_track(unreal.MovieScene3DTransformTrack), f"相机 {label} 变换")
            ts = tt.add_section(); ts.set_range(fr[0], fr[1])
            ch = ts.get_all_channels()
            for c_ in ch[6:9]: c_.set_default(1.0)
            cb = ensure_binding(L, seq, cc, report, f"相机 {label}", parent=b)

            def ftrack(prop, cb=cb, label=label):
                t = replace_tracks(L, cb, _is_float(prop), lambda: cb.add_track(unreal.MovieSceneFloatTrack), f"相机 {label} {prop}")
                t.set_property_name_and_path(prop, prop)
                s_ = t.add_section(); s_.set_range(fr[0], fr[1]); return s_.get_all_channels()[0]
            cams.append(dict(bid=binding_id(seq, b), xf=ch[:6], focal=ftrack("CurrentFocalLength"), aperture=ftrack("CurrentAperture")))
        report.action(f"写入 {len(shots)} 段镜头关键帧与 Camera Cuts")
        cut = next((t for t in seq.get_tracks() if isinstance(t, unreal.MovieSceneCameraCutTrack)), None)
        if cut is None:
            cut = seq.add_track(unreal.MovieSceneCameraCutTrack)
            L.created("Camera Cuts 轨道", lambda: seq.remove_track(cut))
        add_cut = replace_sections(L, cut, "Camera Cuts")
        for si, (f0, f1) in enumerate(shots):
            c = cams[si % len(cams)] if cfg.get("camera.alternate_cameras", True) else cams[0]
            focal0 = camera_pose(keys, seq_to_vmd_time(min(f0 + 5, f1), fps, vmd_fps), axes, sensor[1])[2]
            ap = next((v for lim, v in focus_rule if focal0 >= lim), 16.0)
            c["aperture"].add_key(unreal.FrameNumber(f0), float(ap), interpolation=CON)
            prev = None
            for f in range(f0, f1 + 1):
                loc, (roll, pitch, yaw), focal = anchored_pose(keys, seq_to_vmd_time(f, fps, vmd_fps), axes, sensor[1], anchor)
                if prev is not None:
                    while yaw - prev > 180: yaw -= 360
                    while yaw - prev < -180: yaw += 360
                prev = yaw
                ip = CON if f == f1 else LIN
                for ch_, v in zip(c["xf"], (loc[0], loc[1], loc[2], roll, pitch, yaw)):
                    ch_.add_key(unreal.FrameNumber(f), v, interpolation=ip)
                c["focal"].add_key(unreal.FrameNumber(f), focal, interpolation=ip)
            cs = add_cut(); cs.set_range(f0, f1 + 1); cs.set_camera_binding_id(c["bid"])
        A = p.get("audio")
        if A:
            t = unreal.AssetImportTask()
            for k, v in (("filename", A["path"]), ("destination_path", A["dest"]), ("automated", True), ("replace_existing", True), ("save", True)):
                t.set_editor_property(k, v)
            name = os.path.splitext(os.path.basename(A["path"]))[0]
            existed = EAL.does_asset_exist(f"{A['dest']}/{name}")
            report.action(f"导入音频 {os.path.basename(A['path'])}")
            AT.import_asset_tasks([t])
            snd = next((unreal.load_asset(x) for x in t.get_editor_property("imported_object_paths")), None)
            if snd is None:
                report.error(f"音频导入失败：{A['path']}")
            else:
                if not existed:
                    sp_ = snd.get_path_name().split(".")[0]
                    L.created(f"音频资产 {sp_}", lambda: EAL.delete_asset(sp_))
                rng = audio_section(A["offset"], _sound_duration(snd), fps, fr)
                if rng:
                    at = replace_tracks(L, seq, lambda t_: isinstance(t_, unreal.MovieSceneAudioTrack),
                                        lambda: seq.add_track(unreal.MovieSceneAudioTrack), "音频")
                    s = at.add_section(); s.set_range(rng[0], rng[1]); s.set_sound(snd)
                    if rng[2]:
                        # MovieScene 的 Section 内部时间单位是 tick（与动画段 start_frame_offset 相同；待 UE 实测）
                        s.set_start_offset(unreal.FrameNumber(int(round(rng[2] * ticks_per_frame(seq)))))
                    report.info(f"音频段 [{rng[0]}, {rng[1]})，文件内起点 {rng[2]} 帧")
        stale = [a for a in EAS.get_all_level_actors() if isinstance(a, unreal.CineCameraActor)
                 and a.get_actor_label() in p.get("stale_labels", [])]
        for a in stale:
            L.on_commit(f"删除不再使用的相机 {a.get_actor_label()}", lambda a=a: destroy_managed_actor(seq, a, report, "相机"))
        stale = None
        report.raise_if_errors("镜头导入（执行）")
    refresh_sequencer()
    report.action(f"保存序列 {sp}")
    EAL.save_loaded_asset(seq)
    save_current_level(report)
    report.info(f"完成：{len(shots)} 个镜头，{len(cams)} 台相机")


def run(cfg, report, dry_run):
    p = plan(cfg, report)
    report.raise_if_errors("镜头导入（计划）")
    if p is None:
        return
    if dry_run:
        for s in p["shots"][:10]:
            report.info(f"  镜头 {s[0]}～{s[1]}")
        return
    apply(cfg, p, report)
