# mmdkit/ue/character.py — 角色导入检查（UE 里运行，只读：不写任何资产、不保存、不改关卡）
#
# 用法：py ".../scripts/ue_run.py" <project.toml> character
# 读已经导入 UE 的骨骼网格体和动画，核对它们能不能交给 materials / camera / focus / post 步骤用：
#   骨骼名（[bones]）、材质槽 ↔ PMX 材质、Morph Target、动画和网格体是否同一个骨架、动画长度 ↔ 序列、Physics Asset，
#   并把资产里记录的 FBX 导入设置原样打印出来（导入时到底选了什么，以资产为准，不靠记忆）。
# 规则在 mmdkit/charcheck.py（纯 Python，有离线测试）；这里只负责从 UE 读数据。
# 2026-12-27 在 UE 5.8 用一个 FBX 角色实测通过。每一处读取都有 try/except，
#   读不到只警告「无法读取」，不会把读不到当成通过，也不会因此改动任何东西。
import unreal

from .. import charcheck
from ..naming import map_slots   # noqa: F401  (规则在 charcheck.check_slots)
from .base import find_actor

SCALARS = (bool, int, float, str)


def _try(report, what, fn, default=None):
    try:
        return fn()
    except Exception as e:                                   # noqa: BLE001
        report.warn(f"无法读取{what}（{type(e).__name__}: {e}）：这一项没有核对")
        return default


def _dump_import_data(asset, label, report):
    """把资产的 asset_import_data 里能读的标量字段逐项打印出来（只读）"""
    d = _try(report, f"{label} 的导入数据", lambda: asset.get_editor_property("asset_import_data"))
    if d is None:
        report.info(f"  {label}：没有 asset_import_data（不是从文件导入的，或被清除）")
        return
    src = _try(report, f"{label} 的源文件路径", lambda: list(d.extract_filenames()), [])
    report.info(f"  {label}：导入数据类型 {type(d).__name__}，源文件 {src}")
    n = 0
    for k in sorted(dir(d)):
        if k.startswith("_"):
            continue
        try:
            v = d.get_editor_property(k)
        except Exception:                                    # 方法或不可读属性：跳过
            continue
        if isinstance(v, SCALARS) or hasattr(v, "name") and not callable(v):
            report.info(f"    {k} = {str(v)[:120]}")
            n += 1
    if n == 0:
        report.warn(f"{label}：没读到任何导入设置字段（这个版本的 Python 接口可能没暴露）")


def run(cfg, report, dry_run=False):
    opts, errs = charcheck.options(cfg.get("character_import"))
    for e in errs:
        report.error(e)
    report.raise_if_errors("角色导入检查")
    fps = cfg.get("timing.fps")
    fr = cfg.get("timing.frame_range")
    seq_frames = (fr[1] - fr[0]) if fr and fr[1] > fr[0] else None

    mesh_path = cfg.require("ue.skeletal_mesh")
    mesh = unreal.load_asset(mesh_path)
    if not isinstance(mesh, unreal.SkeletalMesh):
        report.error(f"找不到骨骼网格体 {mesh_path}（或类型不对）")
        return
    skel = _try(report, "网格体的骨架", lambda: mesh.get_editor_property("skeleton"))
    report.info(f"骨骼网格体 {mesh.get_path_name()}；骨架 {skel.get_path_name() if skel else None}")

    # 骨骼：用场景里的角色 Actor 读（和 focus / camera 用的是同一种读法）
    bones = None
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor, required=False)
    if char is not None:
        bones = _try(report, "骨骼名", lambda: [str(n) for n in char.skeletal_mesh_component.get_all_socket_names()])
    else:
        report.warn("场景里找不到角色 Actor：跳过骨骼名核对（materials / camera 步骤同样需要它）")
    if bones is not None:
        report.info(f"  骨骼/插槽名 {len(bones)} 个")
        charcheck.check_bones(bones, cfg.get("bones"), report, "UE 骨架")
        charcheck.leaf_bone_hint(bones, report)

    # 材质槽 ↔ PMX 材质
    slots = _try(report, "材质槽", lambda: [str(s.get_editor_property("material_slot_name")) for s in mesh.get_editor_property("materials")])
    pmx_names = None
    pmx = cfg.get("paths.pmx")
    if pmx:
        try:
            from ..pmx.reader import read_pmx
            pmx_names = [m["name"] for m in read_pmx(pmx, with_geometry=False)["materials"]]
        except Exception as e:                               # noqa: BLE001
            report.warn(f"读不了 PMX {pmx}（{e}）：跳过材质槽对照")
    if slots is not None:
        charcheck.check_slots(slots, pmx_names, report, bool(cfg.get("ue.slot_order_fallback")), "UE 网格体")

    # Morph Target
    morphs = _try(report, "Morph Target", lambda: list(mesh.get_all_morph_target_names() or []))
    if morphs is not None:
        charcheck.check_morphs(len(morphs), opts, report, "UE 网格体")

    # Physics Asset：只报告。MMD 的物理应该已经烘焙进动画；这里有 Physics Asset 不算错，但要知道它在不在
    pa = _try(report, "Physics Asset", lambda: mesh.get_editor_property("physics_asset"))
    report.info(f"  Physics Asset：{pa.get_path_name() if pa else '无'}"
                "（MMD 物理应已烘焙进动画；有 Physics Asset 时，别让它在角色上再模拟一遍）")

    # 动画
    apath = cfg.get("ue.animation")
    if apath:
        anim = unreal.load_asset(apath)
        if not isinstance(anim, unreal.AnimSequence):
            report.error(f"ue.animation = {apath} 不是 AnimSequence")
        else:
            askel = _try(report, "动画的骨架", lambda: anim.get_editor_property("skeleton"))
            if skel is not None and askel is not None and askel.get_path_name() != skel.get_path_name():
                report.error(f"动画骨架 {askel.get_path_name()} ≠ 网格体骨架 {skel.get_path_name()}：这个动画不能用在这个网格体上")
            length = _try(report, "动画长度", lambda: float(anim.get_play_length()))
            charcheck.check_animation_length(length, fps, seq_frames, cfg.get("camera.hold_last_frame", True), opts, report, "UE 动画")
            _dump_import_data(anim, "动画", report)
    else:
        report.info("项目没有指定 ue.animation：跳过动画核对（camera 步骤会要求它，除非序列里已有角色动画轨）")
    _dump_import_data(mesh, "骨骼网格体", report)
    report.info("角色导入检查完成：只读，没有改动任何资产")
