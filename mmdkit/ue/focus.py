# mmdkit/ue/focus.py — 逐帧烘焙对焦距离（[post.focus] mode = "bake_eyes"）
#   焦点 = 两眼中点往镜头方向 eye_front_cm；镜头在脑后时平滑过渡到后脑表面（back_of_head_radius_cm）
#   同时可把头部中心/朝向写进 MPC（材质的脸部球面法线用）
#   镜头读 Camera Cuts；骨骼采样处理所有动画段（不能只看第一段）；
#   缓存签名覆盖段参数/播放速度/倒放/角色完整变换；相机/角色按配置定位。
import math

import unreal

from .base import EAL, find_actor, ensure_writable, child_bindings, save_current_level, ticks_per_frame
from .sequence import camera_bindings, per_frame_camera
from .anim import sample_bones, pick_bone_set
from .materials import mpc_path
from ..ledger import Ledger
from .lifecycle import replace_tracks, refresh_sequencer

LIN = unreal.MovieSceneKeyInterpolation.LINEAR
CON = unreal.MovieSceneKeyInterpolation.CONSTANT


def _sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def _norm(a):
    n = math.sqrt(_dot(a, a)) or 1.0
    return (a[0] / n, a[1] / n, a[2] / n)


def run(cfg, report, dry_run):
    F = cfg.style.get("post", {}).get("focus", {})
    if F.get("mode", "off") == "off":
        report.info("post.focus.mode = off：不烘焙对焦"); return
    seq = unreal.load_asset(cfg.require("ue.sequence"))
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor)
    if seq is None: report.error("找不到序列")
    report.raise_if_errors("对焦")
    eyes = pick_bone_set(char, cfg.get("bones.eyes", []), report, "眼睛骨骼")
    head, neck = cfg.get("bones.head"), cfg.get("bones.neck")
    report.raise_if_errors("对焦")
    cams = camera_bindings(cfg, seq, report)
    fr = cfg.require("timing.frame_range")
    owner, pose, starts, ends = per_frame_camera(seq, cams, report, fr, cfg.get("camera.cuts"))
    if not pose:
        report.error("没有读到任何相机逐帧关键帧（先跑 camera）")
    for label, c in cams.items():
        if not child_bindings(seq, c["binding"]):
            report.error(f"{label} 没有相机组件绑定（先跑 camera）")
    bones = list(eyes) + [b for b in (head, neck) if b]
    if not report.errors and sample_bones(cfg, seq, char, bones, sorted(pose), report, "focus", verify_only=True) is None and not report.errors:
        report.error("对焦：骨骼采样验证失败")
    report.raise_if_errors("对焦（计划）")
    report.plan(f"为 {len(pose)} 帧烘焙对焦距离与光圈（{list(cams)}）"
                + ("，并写头部中心/朝向到 MPC" if F.get("write_head_mpc", True) and EAL.does_asset_exist(mpc_path(cfg)) else ""))
    if dry_run:
        return
    ensure_writable(cfg, report)
    with Ledger(report, "对焦") as L:
        data = sample_bones(cfg, seq, char, bones, sorted(pose), report, "focus")
        if data is None:
            report.raise_if_errors("对焦")
        front_cm, back_r = float(F.get("eye_front_cm", 2.0)), float(F.get("back_of_head_radius_cm", 9.0))
        dist, headk = {}, {}
        for f, p in pose.items():
            v = data.get(f)
            if v is None: continue
            loc = tuple(p[:3]); pr, yw = math.radians(p[4]), math.radians(p[5])
            fwd = (math.cos(pr) * math.cos(yw), math.cos(pr) * math.sin(yw), math.sin(pr))
            eye = tuple(sum(v[b][k] for b in eyes) / len(eyes) for k in range(3))
            d = _dot(_sub(eye, loc), fwd) - front_cm
            if head and neck:
                up = _norm(_sub(v[head], v[neck])); ve = _sub(eye, v[head]); k = _dot(ve, up)
                front = _norm((ve[0] - k * up[0], ve[1] - k * up[1], ve[2] - k * up[2]))
                c = _dot(front, _norm(_sub(loc, eye)))
                t = min(1.0, max(0.0, -c / 0.5))
                center = tuple(eye[i] - front[i] * 7 for i in range(3))
                headk[f] = (center, front)
                if t > 0:
                    d = d + (_dot(_sub(center, loc), fwd) - back_r - d) * t
            dist[f] = max(15.0, d)
        rule = F.get("aperture_rule", [[0, 16.0]]); strength = float(F.get("dof_strength", 1.0))
        for label, c in cams.items():
            comp = next((b for b in child_bindings(seq, c["binding"])), None)
            if comp is None:
                report.error(f"{label} 没有相机组件绑定"); continue
            def track(name, path, comp=comp):          # 新轨道写完后才删旧轨道（lifecycle.replace_tracks）
                t = replace_tracks(L, comp, lambda t_: isinstance(t_, unreal.MovieSceneFloatTrack) and str(t_.get_property_name()) == name,
                                   lambda: comp.add_track(unreal.MovieSceneFloatTrack), f"{label} {name}")
                t.set_property_name_and_path(name, path)
                s = t.add_section(); s.set_range(fr[0], fr[1]); return s.get_all_channels()[0]
            cf, ca = track("ManualFocusDistance", "FocusSettings.ManualFocusDistance"), track("CurrentAperture", "CurrentAperture")
            mine = sorted(f for f in dist if owner.get(f) == label)
            for f in mine:
                cf.add_key(unreal.FrameNumber(f), dist[f], interpolation=CON if f in ends else LIN)
            focal_t = next((t for t in comp.get_tracks() if isinstance(t, unreal.MovieSceneFloatTrack) and str(t.get_property_name()) == "CurrentFocalLength"), None)
            fk = {k.get_time().frame_number.value: k.get_value() for k in focal_t.get_sections()[0].get_all_channels()[0].get_keys()} if focal_t else {}
            for f0 in sorted(s for s in starts if owner.get(s) == label):
                focal = fk.get(f0 + 5, fk.get(f0, 35.0))
                ap = 22.0 if strength <= 0 else next((v for lim, v in rule if focal >= lim), 16.0) / strength
                ca.add_key(unreal.FrameNumber(f0), max(1.2, min(22.0, ap)), interpolation=CON)
            cc = c["actor"].get_cine_camera_component(); fs = cc.get_editor_property("focus_settings")
            fs.set_editor_property("focus_method", unreal.CameraFocusMethod.MANUAL); cc.set_editor_property("focus_settings", fs)
            report.info(f"{label}：{len(mine)} 个对焦关键帧")
        if F.get("write_head_mpc", True) and headk and EAL.does_asset_exist(mpc_path(cfg)):
            mpc = unreal.load_asset(mpc_path(cfg))
            tr = next((t for t in seq.get_tracks() if isinstance(t, unreal.MovieSceneMaterialParameterCollectionTrack) and t.get_editor_property("mpc") == mpc), None)
            if tr is None:
                tr = seq.add_track(unreal.MovieSceneMaterialParameterCollectionTrack); tr.set_editor_property("mpc", mpc)
            ms = tr.get_sections()[0] if tr.get_sections() else tr.add_section()
            ms.set_range(fr[0], fr[1]); ms.remove_color_parameter("HeadCenter"); ms.remove_color_parameter("HeadFront")
            tpf = ticks_per_frame(seq)
            for f in sorted(headk):
                c_, fr_ = headk[f]; fn = unreal.FrameNumber(int(round(f * tpf)))
                ms.add_color_parameter_key("HeadCenter", fn, unreal.LinearColor(c_[0], c_[1], c_[2], 0.0), LIN)
                ms.add_color_parameter_key("HeadFront", fn, unreal.LinearColor(fr_[0], fr_[1], fr_[2], 0.0), LIN)
            report.info(f"头部中心/朝向 {len(headk)} 帧 → {mpc.get_name()}")
        report.raise_if_errors("对焦（执行）")
    refresh_sequencer()
    report.action("保存序列"); report.touch(seq)
    EAL.save_loaded_asset(seq)
    save_current_level(report)          # 相机的对焦方式改成了手动，属于关卡里的 Actor
