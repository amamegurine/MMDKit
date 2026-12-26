# mmdkit/ue/switching.py — shots 步骤：按 [switch] 写角色隐藏轨和场景位置轨
#   只管自己建的轨道；同一个绑定上有别人的同类轨道时报错，不会覆盖
#   自己建过哪些轨道记在序列资产的元数据 MMDKit_Switch 里（UE 5.8 实测：可视性轨道改不了显示名，不能靠名字认）
import unreal

from .. import switching
from ..ledger import Ledger
from .base import EAL, bindings_for_actor, ensure_writable, find_actor, save_current_level, save
from .lifecycle import close_open_sequence, ensure_binding, refresh_sequencer

NAME = "MMDKit_Switch"
CON = unreal.MovieSceneKeyInterpolation.CONSTANT


def _tracks(b, cls, mine):
    """(自己建的, 别人的)"""
    ts = [t for t in b.get_tracks() if isinstance(t, cls)]
    return [t for t in ts if t.get_name() in mine], [t for t in ts if t.get_name() not in mine]


def run(cfg, report, dry_run=False, save_it=False):
    sw = cfg.get("switch"); fr = cfg.require("timing.frame_range")
    if not sw: report.info("项目配置没有 [switch]，没有要换的角色或场景"); return
    seq = unreal.load_asset(cfg.require("ue.sequence")); items = []; low = float(sw.get("park_z", -100000.0))
    close_open_sequence(report, "读场景的原位置之前，先让 Sequencer 还原预览")
    if not isinstance(seq, unreal.LevelSequence): report.error(f"找不到序列 {cfg.require('ue.sequence')}")
    mine = set((EAL.get_metadata_tag(seq, NAME) or "").split("|")) if isinstance(seq, unreal.LevelSequence) else set(); names = []
    for how in ("hide", "park"):
        for n in sw.get(how) or []:
            a = find_actor({"label": n}, report, f"[switch] {n}")
            if a is None or not isinstance(seq, unreal.LevelSequence): continue
            cls = unreal.MovieSceneVisibilityTrack if how == "hide" else unreal.MovieScene3DTransformTrack
            for b in bindings_for_actor(seq, a):
                if _tracks(b, cls, mine)[1]: report.error(f"{n} 的绑定上已有别的{'可视性' if how == 'hide' else '变换'}轨道：先手动删掉，或不要把它写进 [switch]")
            root = a.get_editor_property("root_component")
            if how == "park" and (root is None or root.get_editor_property("mobility") != unreal.ComponentMobility.MOVABLE): report.error(f"{n} 的根组件不是「可移动」，挪不走")
            elif how == "park" and root.get_editor_property("relative_location").z < low / 2: report.error(f"{n} 现在就停在地下：先把它放回原位再运行")
            k = switching.keys(sw, n); items.append((n, how, a, cls, k)); report.plan(f"{n}：{'隐藏' if how == 'hide' else '挪走'}切换，{len(k)} 个键")
    report.raise_if_errors("换人换景（计划）")
    if dry_run: return
    ensure_writable(cfg, report)
    with Ledger(report, "换人换景") as L:
        for n, how, a, cls, ks in items:
            b = ensure_binding(L, seq, a, report, f"[switch] {n}")
            if b is None: report.raise_if_errors("换人换景（绑定）")
            old = _tracks(b, cls, mine)[0]; report.action(f"{n}：写 {len(ks)} 个切换键"); t = b.add_track(cls); names.append(t.get_name()); L.created(f"{n} 切换轨道", lambda b=b, t=t: b.remove_track(t))
            for o in old: L.on_commit(f"删除 {n} 旧的切换轨道", lambda b=b, o=o: b.remove_track(o))
            if how == "hide":
                t.set_property_name_and_path("bHidden", "bHidden"); s = t.add_section(); s.set_range(fr[0], fr[1]); ch = s.get_all_channels()[0]
                for f, v in ks: ch.add_key(unreal.FrameNumber(f), v)                         # 可视性轨：True = 显示
                k = getattr(a, "skeletal_mesh_component", None)
                if k: k.set_editor_property("visibility_based_anim_tick_option", unreal.VisibilityBasedAnimTickOption.ALWAYS_TICK_POSE_AND_REFRESH_BONES)
            else:
                r = a.get_editor_property("root_component"); p, q, sc = (r.get_editor_property(x) for x in ("relative_location", "relative_rotation", "relative_scale3d"))
                t.set_display_name("MMDKit 换景"); s = t.add_section(); s.set_range(fr[0], fr[1]); ch = s.get_all_channels()
                for i, v in enumerate((p.x, p.y, p.z, q.roll, q.pitch, q.yaw, sc.x, sc.y, sc.z)): ch[i].set_default(float(v))
                for f, v in ks: ch[2].add_key(unreal.FrameNumber(f), float(p.z if v else p.z + low), interpolation=CON)
        report.raise_if_errors("换人换景（执行）")
        EAL.set_metadata_tag(seq, NAME, "|".join(names))
    refresh_sequencer(); report.touch(seq)
    if save_it: report.action("保存序列"); save(seq); save_current_level(report)
