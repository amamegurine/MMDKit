# mmdkit/ue/anim.py — 从动画资产快速取骨骼世界位置（带验证和缓存）
#   不能只看第一段动画，也不能忽略段偏移：读角色绑定上的全部骨骼动画段 → anim_timing 换算 → AnimPoseExtensions 取姿势，
#   每次都抽几帧和「真正推进序列」比对，超过阈值直接判错（不会静默使用错误数据）。
import os

import unreal

from .. import cache
from ..anim_timing import frame_to_anim, signature_fields
from .base import LSE, find_binding, ticks_per_frame


def _xyz(v):
    """UE 5.8 的 Vector 不再保证可迭代。"""
    return [float(v.x), float(v.y), float(v.z)]


def read_sections(seq, binding, fps, report):
    tpf = ticks_per_frame(seq)
    secs = []
    for t in binding.get_tracks():
        if not isinstance(t, unreal.MovieSceneSkeletalAnimationTrack):
            continue
        for s in t.get_sections():
            pr = s.get_editor_property("params")
            an = pr.get_editor_property("animation")
            if an is None:
                report.warn("骨骼动画段没有动画资产，跳过"); continue
            rate = pr.get_editor_property("play_rate")
            try:
                rate = float(rate)
            except Exception:                      # 5.8：MovieSceneTimeWarpVariant
                try: rate = float(rate.to_fixed_play_rate())
                except Exception:
                    report.error(f"动画段 {s.get_start_frame()}～{s.get_end_frame()}：播放速度不是固定值（时间曲线？），"
                                 "快速骨骼采样不支持这种段；请改成固定播放速度"); continue
            def sec_of(key):
                try: return pr.get_editor_property(key).value / tpf / fps
                except Exception: return 0.0
            secs.append(dict(anim=an.get_path_name(), anim_asset=an, start=s.get_start_frame(), end=s.get_end_frame(),
                             anim_length=an.get_play_length(), start_offset=sec_of("start_frame_offset"),
                             end_offset=sec_of("end_frame_offset"), play_rate=rate,
                             reverse=bool(pr.get_editor_property("reverse")) if hasattr(pr, "get_editor_property") else False,
                             loop=True))
    secs.sort(key=lambda x: x["start"])
    if not secs:
        report.error("角色绑定上没有骨骼动画段")
    return secs


def _transform_sig(actor):
    t = actor.get_actor_transform()
    q = t.rotation
    return [round(t.translation.x, 3), round(t.translation.y, 3), round(t.translation.z, 3),
            round(q.x, 5), round(q.y, 5), round(q.z, 5), round(q.w, 5),
            round(t.scale3d.x, 4), round(t.scale3d.y, 4), round(t.scale3d.z, 4)]


def _seq_eval(seq, smc, f, bones):
    LSE.set_global_position(unreal.MovieSceneSequencePlaybackParams(
        frame=unreal.FrameTime(unreal.FrameNumber(f)), position_type=unreal.MovieScenePositionType.FRAME,
        update_method=unreal.UpdatePositionMethod.JUMP))
    LSE.force_update()
    return {b: _xyz(smc.get_socket_location(b)) for b in bones}


def sample_bones(cfg, seq, actor, bones, frames, report, cache_name, tol_cm=1.0, verify_frames=4, verify_only=False):
    """返回 {帧: {骨骼: [x,y,z]}}（世界坐标）。bones 必须都存在于网格体上。
    verify_only=True（计划/Dry Run 用）：只做骨骼/段/播放速度检查和抽帧验证，不全量采样、不写缓存；成功返回 {}"""
    fps = cfg.require("timing.fps")
    smc = actor.skeletal_mesh_component
    sockets = {str(n) for n in smc.get_all_socket_names()}
    miss = [b for b in bones if b not in sockets]
    if miss:
        report.error(f"网格体上没有骨骼 {miss}"); return None
    binding = find_binding(seq, actor, report, "角色")
    if binding is None:
        return None
    secs = read_sections(seq, binding, fps, report)
    if not secs:
        return None
    try:
        mesh = smc.get_skeletal_mesh_asset()
    except Exception:
        mesh = smc.get_editor_property("skeletal_mesh")
    sig = signature_fields([dict(s, mesh=mesh.get_path_name() if mesh else None) for s in secs], _transform_sig(actor),
                           dict(bones=sorted(bones), frames=[min(frames), max(frames), len(frames)], fps=fps))
    path = os.path.join(cfg.require("paths.cache_dir"), f"bones_{cache_name}.json")
    data = cache.load(path, sig, report)
    if data is not None and not verify_only:
        return {int(k): v for k, v in data.items()}
    if data is not None:
        report.info("骨骼缓存有效（执行阶段会直接使用）；计划阶段仍做抽帧验证：缓存只说明输入没变，不代表 UE 求值一致")
    APE = unreal.AnimPoseExtensions
    opt = unreal.AnimPoseEvaluationOptions()
    try: opt.set_editor_property("optional_skeletal_mesh", mesh)
    except Exception: pass
    WT = smc.get_world_transform()

    def pose_eval(f):
        i, t = frame_to_anim(f, secs, fps)
        if i is None:
            return None
        an = secs[i]["anim_asset"]
        pose = APE.get_anim_pose_at_time(an, t, opt)
        return {b: _xyz(WT.transform_location(APE.get_bone_pose(pose, b, unreal.AnimPoseSpaces.WORLD).translation)) for b in bones}

    # 验证：同一帧推进两次序列（第一次跳帧骨骼可能还没刷新），和快速方法比对
    LSE.open_level_sequence(seq)
    _seq_eval(seq, smc, frames[0], bones)
    picks = [frames[int(k * (len(frames) - 1) / max(1, verify_frames - 1))] for k in range(verify_frames)]
    worst = 0.0
    for f in picks:
        _seq_eval(seq, smc, f, bones); ref = _seq_eval(seq, smc, f, bones)
        fast = pose_eval(f)
        if fast is None:
            report.error(f"帧 {f} 不在任何动画段里"); return None
        err = max(sum((ref[b][k] - fast[b][k]) ** 2 for k in range(3)) ** 0.5 for b in bones)
        worst = max(worst, err)
        report.info(f"骨骼采样验证 帧 {f}：快速方法 vs 推进序列 误差 {err:.2f} cm")
    if worst > tol_cm:
        report.error(f"快速骨骼采样误差 {worst:.2f} cm > {tol_cm} cm：段参数换算和 UE 不一致（倒放/循环/首循环偏移等），"
                     f"本次不使用快速结果。检查 anim_timing.py，或把 verify 的帧发给开发者")
        return None
    if verify_only:
        return {}
    out = {}
    with unreal.ScopedSlowTask(len(frames), "采样骨骼…") as task:
        task.make_dialog(True)
        for k, f in enumerate(frames):
            if task.should_cancel():
                report.error("已取消"); return None
            if k % 100 == 0:
                task.enter_progress_frame(min(100, len(frames) - k))
            v = pose_eval(f)
            if v is not None:
                out[f] = v
    cache.save(path, sig, out)
    report.info(f"骨骼采样 {len(out)} 帧 → 缓存 {path}")
    return out


def pick_bone_set(actor, candidates, report, what):
    """candidates: [["a","b"], ["c","d"], ...]，返回第一组全部存在的；都不存在 → 错误"""
    names = {str(n) for n in actor.skeletal_mesh_component.get_all_socket_names()}
    for grp in candidates:
        grp = grp if isinstance(grp, list) else [grp]
        if all(b in names for b in grp):
            return grp
    report.error(f"{what}：候选骨骼 {candidates} 一组都找不到")
    return None
