# mmdkit/ue/physics.py — 头发 / 布料物理：录制的结果写成动画，并在「烘焙好的动画」和「实时物理」之间切换
#
#   bake     把 [physics] 指定的录制写进动画副本，再切到固定动画。原动画和物理蓝图都不改
#   physics  --mode=status（默认，只读）/ baked / live
# 物理必须挂在网格体的 Post Process 动画蓝图上：固定动画时关掉它（disable_post_process_blueprint），实时时打开。
# 换段：整首歌用 main_take，takes 里的镜头换成另一条录制；每条录制各写成一个动画，在 Sequencer 里按段拼接，段内不跨接缝插值。
import os

import unreal

from .. import boneio, physics as P
from ..ledger import Ledger
from ..report import FlowError
from .base import EAL, ensure_writable, find_actor, find_binding, save, save_current_level, ticks_per_frame
from .lifecycle import refresh_sequencer

ANIM_TRACK = unreal.MovieSceneSkeletalAnimationTrack


def takes_dir(cfg): return os.path.join(cfg.require("paths.cache_dir"), "takes")


def config(cfg, report):
    ph = cfg.get("physics")
    if not ph:
        report.error("项目配置没有 [physics]：要写清哪些角色、哪些骨骼受物理影响（见 projects/_template/project.toml）")
        raise FlowError("缺少 [physics]")
    return ph


def _open(cfg, report):
    seq = unreal.load_asset(cfg.require("ue.sequence"))
    if not isinstance(seq, unreal.LevelSequence):
        report.error(f"找不到序列 {cfg.require('ue.sequence')}"); raise FlowError("找不到序列")
    out = []
    for a in config(cfg, report)["actors"]:
        actor = find_actor({"label": a["label"]}, report, f"角色 {a['label']}", unreal.SkeletalMeshActor)
        b = find_binding(seq, actor, report, f"角色 {a['label']}") if actor else None
        tr = [t for t in b.get_tracks() if isinstance(t, ANIM_TRACK)] if b else []
        if b and len(tr) != 1: report.error(f"{a['label']}：骨骼动画轨有 {len(tr)} 条（应为 1）")
        out.append((a, actor, tr[0] if len(tr) == 1 else None))
    report.raise_if_errors("物理（定位）")
    return seq, out


def _clip(path, report, what):
    a = unreal.load_asset(path) if EAL.does_asset_exist(path) else None
    if not isinstance(a, unreal.AnimSequence): report.error(f"{what}：找不到动画 {path}"); return None
    return a


def _state(actor, track, assets, live):
    """'baked' / 'live' / '不一致'，以及段数"""
    off = actor.skeletal_mesh_component.get_editor_property("disable_post_process_blueprint")
    names = set()
    for s in track.get_sections():
        an = s.get_editor_property("params").get_editor_property("animation")
        names.add(an.get_path_name().split(".")[0] if an else "")
    n = len(track.get_sections())
    if off and names and names <= set(assets.values()): return "baked", n
    if not off and names == {live}: return "live", n
    return "不一致", n


def _set_params(sec, clip, offset_ticks):
    p = sec.get_editor_property("params")
    p.set_editor_property("animation", clip); p.set_editor_property("start_frame_offset", unreal.FrameNumber(int(offset_ticks)))
    sec.set_editor_property("params", p)


def _lay(L, track, parts, tpf, base, label):
    """parts：[(起, 止, 动画)]。新段全部放好后才删旧段"""
    old, new = list(track.get_sections()), []

    def undo():
        for s in new: track.remove_section(s)
    L.created(f"{label} 动画段", undo)
    for a, z, clip in parts:
        s = track.add_section(); new.append(s); s.set_range(a, z); _set_params(s, clip, round((a - base) * tpf))
    for s in old: L.on_commit(f"删除 {label} 旧的动画段", lambda s=s: track.remove_section(s))


def switch(cfg, report, mode, opened=None):
    ph = config(cfg, report); fr = cfg.require("timing.frame_range"); main = ph.get("main_take", "main")
    seq, items = opened or _open(cfg, report); todo = []
    for a, actor, track in items:
        assets = P.baked_assets(a, main); now, n = _state(actor, track, assets, a["animation"].split(".")[0])
        report.info(f"{a['label']}：现在是{ {'baked': '固定动画', 'live': '实时物理'}.get(now, '设置不一致') }（{n} 段）")
        if mode == "status":
            if now == "不一致": report.warn(f"{a['label']}：动画和物理开关对不上，用 --mode=baked 或 --mode=live 重设")
            continue
        if mode == "baked":
            clips = {t: _clip(p, report, a["label"]) for t, p in assets.items()}
            parts = [(s, e, clips[t]) for s, e, t in P.pieces(fr, main, a.get("takes"))]
        else:
            parts = [(fr[0], fr[1], _clip(a["animation"], report, a["label"]))]
        todo.append((a, actor, track, parts))
        report.plan(f"{a['label']} → {'固定动画' if mode == 'baked' else '实时物理'}，{len(parts)} 段")
    if mode == "status": return
    report.raise_if_errors("物理（计划）")
    if report.dry_run: return
    ensure_writable(cfg, report); tpf = ticks_per_frame(seq)
    with Ledger(report, "切换物理") as L:
        for a, actor, track, parts in todo:
            report.action(f"{a['label']}：动画段 {len(parts)} 段，物理蓝图{'关' if mode == 'baked' else '开'}")
            _lay(L, track, parts, tpf, fr[0], a["label"])
            actor.skeletal_mesh_component.set_editor_property("disable_post_process_blueprint", mode == "baked")
    refresh_sequencer(); report.touch(seq)
    report.info("只改了内存；要保留就保存序列和关卡（或加 --save）")


def run(cfg, report, mode="status", save_it=False):
    if mode not in ("status", "baked", "live"):
        report.error(f"--mode = {mode!r} 不合法（可选 status / baked / live）"); return
    switch(cfg, report, mode)
    if save_it and mode != "status" and not report.dry_run: _save(cfg, report)


def _save(cfg, report):
    seq = unreal.load_asset(cfg.require("ue.sequence")); report.action("保存序列"); save(seq); save_current_level(report)


# —— 写入 ——

def _pose_reader(clip, names):
    X, opt, sp = unreal.AnimPoseExtensions, unreal.AnimPoseEvaluationOptions(), unreal.AnimPoseSpaces.LOCAL
    cache = {}

    def at(frame, i):
        if frame not in cache:
            if len(cache) > 8: cache.clear()
            cache[frame] = X.get_anim_pose_at_frame(clip, frame, opt)
        t = X.get_bone_pose(cache[frame], names[i], sp); p, q, s = t.translation, t.rotation, t.scale3d
        return (p.x, p.y, p.z, q.x, q.y, q.z, q.w, s.x, s.y, s.z)
    return at


def _spread(lo, hi, n): return sorted({lo + (hi - lo) * k // max(1, n - 1) for k in range(n)})


def _write(L, src, dst_path, take, a, fr, fps, need, report):
    """把一条录制写成 src 的副本。need：[(起, 止)] 这条录制真正会用到的帧"""
    total = int(round(src.get_play_length() * fps)); base = fr[0]          # 动画第 0 帧 = 序列的起始帧
    read = _pose_reader(src, take.bones)
    free = [i for i, b in enumerate(take.bones) if P.is_free(b, a["bones"])]
    body = [i for i, b in enumerate(take.bones) if not P.is_free(b, a["bones"])]
    n = unreal.AnimationLibrary.get_num_frames(src)
    if abs(n - total) > 1: report.error(f"{a['label']}：{src.get_name()} 有 {n} 帧、{src.get_play_length():.3f} 秒，不是 timing.fps = {fps} 采样的；请用和序列相同的帧率导入动作"); return None
    if not free: report.error(f"{a['label']}：没有骨骼匹配前缀 {a['bones']}"); return None
    test = [f for s, e in need for f in _spread(s + 3, e - 4, 5) if s + 2 <= f < e - 2] or [need[0][0]]
    shift, err = boneio.best_shift(lambda f, i: read(f - base, i), take.local, test, body)
    report.info(f"{a['label']}：录制与原动画对齐，偏移 {shift} 帧（误差 {err[shift]:.5f}；其余 " + "，".join(f"{k}:{v:.3f}" for k, v in sorted(err.items()) if k != shift) + "）")
    if err[shift] > .01:
        report.error(f"{a['label']}：录制的身体动作和 {src.get_name()} 对不上（误差 {err[shift]:.3f}）：是不是换了动作之后没有重录？"); return None
    odd = [take.bones[i] for i in body if max(boneio.pose_distance(read(f - base, i), take.local(f + shift, i)) for f in test) > .02]
    if odd: report.warn(f"{a['label']}：{len(odd)} 根骨骼也被改动了，但不在 bones 前缀里，不会写入：{odd[:8]}")
    if EAL.does_asset_exist(dst_path):
        report.action(f"替换 {dst_path}")
        if not EAL.delete_asset(dst_path): report.error(f"删不掉旧的 {dst_path}（正在使用？）"); return None
    else: report.action(f"新建 {dst_path}")
    dst = EAL.duplicate_asset(src.get_path_name().split(".")[0], dst_path)
    if dst is None: report.error(f"复制动画失败：{dst_path}"); return None
    L.created(f"动画 {dst_path}", lambda: EAL.delete_asset(dst_path))
    c = dst.get_editor_property("controller"); have = {str(x) for x in unreal.AnimationLibrary.get_animation_track_names(dst)}; bad = []
    c.open_bracket("MMDKit bake", False)
    try:
        for i in free:
            b = take.bones[i]; rows = boneio.continuous([take.local(k + base + shift, i) for k in range(total + 1)])
            if b not in have: c.add_bone_curve(b, False)
            if not c.set_bone_track_keys(b, [unreal.Vector(*r[:3]) for r in rows], [unreal.Quat(*r[3:7]) for r in rows], [unreal.Vector(*r[7:]) for r in rows], False): bad.append(b)
    finally:
        c.close_bracket(False)
    if bad: report.error(f"{a['label']}：{len(bad)} 根骨骼写入失败：{bad[:6]}"); return None
    back = _pose_reader(dst, take.bones)
    worst = max(boneio.pose_distance(back(f - base, i), take.local(f + shift, i)) for f in test for i in free)
    (report.info if worst < .01 else report.error)(f"{a['label']}：写入 {len(free)} 根骨骼 × {total + 1} 帧，读回最大差 {worst:.5f}")
    save(dst); report.touch(dst)
    return dst


def bake(cfg, report, save_it=False):
    ph = config(cfg, report); fr = cfg.require("timing.frame_range"); fps = cfg.require("timing.fps"); main = ph.get("main_take", "main")
    opened = _open(cfg, report); jobs = []
    for a, actor, _ in opened[1]:
        src = _clip(a["animation"], report, a["label"]); parts = P.pieces(fr, main, a.get("takes"))
        for t, path in P.baked_assets(a, main).items():
            need = [(s, e) for s, e, n in parts if n == t]
            if not need: continue
            try: take = boneio.load_take(os.path.join(takes_dir(cfg), t), a["label"])
            except (OSError, ValueError, KeyError) as e:
                report.error(f"{a['label']}：读不到录制 {t}（{e}）：先跑 record --take={t}"); continue
            miss = [n for n in need if not take.has(*n)]
            if miss: report.error(f"{a['label']}：录制 {t} 只有第 {take.first}～{take.last} 帧，缺 {miss}"); continue
            jobs.append((a, src, path, take, need)); report.plan(f"{a['label']}：录制 {t} → {path}")
    report.raise_if_errors("烘焙（计划）")
    if report.dry_run: return
    ensure_writable(cfg, report)
    with Ledger(report, "烘焙") as L:
        for a, src, path, take, need in jobs:
            _write(L, src, path, take, a, fr, fps, need, report); report.raise_if_errors("烘焙（写入）")
        switch(cfg, report, "baked", opened)
    if save_it: _save(cfg, report)
