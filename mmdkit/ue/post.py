# mmdkit/ue/post.py — 按 Style Profile [post] 设置后期：曝光、泛光（含卷积核）、色差、动态模糊量、
#   屏幕空间边缘光（后期材质）、角色遮罩材质、接地影贴花
import os
import re

import unreal

from ..bloom_kernel import make_kernel, write_exr
from ..compile_result import check_recompile
from ..graphsig import TAG as GRAPH_TAG, graph_signature_digests, graph_signature_objects
from ..ground import validate_ground, check_unique, parse_hit, trace_summary, TRACE_CHANNELS
from .base import load_managed_world_partition_actors, mark_graph
from .base import EAS, EAL, MEL, AT, capability, bindings_for_actor, find_actor, find_actors, ensure_writable, load_or_create, save, save_current_level, set_prop, import_files, cvar_int
from .anim import sample_bones, pick_bone_set
from ..ledger import Ledger
from .lifecycle import reuse_or_spawn, ensure_binding, replace_tracks, refresh_sequencer
from . import postplus

LIN = unreal.MovieSceneKeyInterpolation.LINEAR


def _pp_set(pp, k, v, report):
    try:
        pp.set_editor_property("override_" + k, True); pp.set_editor_property(k, v); return True
    except Exception as e:
        report.error(f"后期设置 {k} 失败：{e}"); return False


def _new_pp_material(path, domain, location, report):
    m = load_or_create(path, unreal.Material, unreal.MaterialFactoryNew(), report)
    MEL.delete_all_material_expressions(m)
    m.set_editor_property("material_domain", domain)
    if location is not None:
        m.set_editor_property("blendable_location", location)
    return m


class _G:
    def __init__(self, m, report): self.m, self.r, self.Y = m, report, {}
    def n(self, cls, col, **kw):
        y = self.Y.get(col, 0); self.Y[col] = y + 130
        e = MEL.create_material_expression(self.m, cls, -2000 + col * 260, y)
        for k, v in kw.items(): e.set_editor_property(k, v)
        return e
    def c(self, a, ao, b, bi):
        if not MEL.connect_material_expressions(a, ao, b, bi): self.r.error(f"{self.m.get_name()}: 连线失败 → {bi}")
    def op(self, cls, a, b, col, ao="", bo=""):
        e = self.n(cls, col); self.c(a, ao, e, "A"); self.c(b, bo, e, "B"); return e
    def k(self, v, col): return self.n(unreal.MaterialExpressionConstant, col, r=float(v))
    def sp(self, name, v): return self.n(unreal.MaterialExpressionScalarParameter, 0, parameter_name=name, default_value=float(v), group="MMDKit")
    def vp(self, name, v): return self.n(unreal.MaterialExpressionVectorParameter, 0, parameter_name=name, default_value=unreal.LinearColor(*(list(v) + [1])[:4]), group="MMDKit")
    def r_of(self, tid, uv, col):
        t = self.n(unreal.MaterialExpressionSceneTexture, col, scene_texture_id=tid)
        if uv is not None: self.c(uv, "", t, "UVs")
        k = self.n(unreal.MaterialExpressionComponentMask, col + 1, r=True, g=False, b=False, a=False); self.c(t, "Color", k, ""); return k


def build_rim_material(path, R, report):
    """左右相邻像素深度落差 → 外轮廓；只在 Custom Depth ≈ Scene Depth 的角色像素上"""
    loc = unreal.BlendableLocation.BL_SCENE_COLOR_BEFORE_DOF if R.get("location", "before_dof") == "before_dof" else unreal.BlendableLocation.BL_SCENE_COLOR_AFTER_TONEMAPPING
    m = _new_pp_material(path, unreal.MaterialDomain.MD_POST_PROCESS, loc, report); g = _G(m, report)
    uv = g.n(unreal.MaterialExpressionScreenPosition, 1)
    uvp = g.n(unreal.MaterialExpressionComponentMask, 2, r=True, g=True, b=False, a=False); g.c(uv, "ViewportUV", uvp, "")
    vs = g.n(unreal.MaterialExpressionViewSize, 1)
    vsx = g.n(unreal.MaterialExpressionComponentMask, 2, r=True, g=False, b=False, a=False); g.c(vs, "", vsx, "")
    vsy = g.n(unreal.MaterialExpressionComponentMask, 2, r=False, g=True, b=False, a=False); g.c(vs, "", vsy, "")
    dx = g.op(unreal.MaterialExpressionDivide, g.op(unreal.MaterialExpressionMultiply, g.sp("RimWidthPx", R.get("width_px", 3.0)),
              g.op(unreal.MaterialExpressionDivide, vsy, g.k(1080.0, 2), 3), 4), vsx, 5)
    off = g.op(unreal.MaterialExpressionAppendVector, dx, g.k(0.0, 5), 6)
    uvL = g.op(unreal.MaterialExpressionSubtract, uvp, off, 7); uvR = g.op(unreal.MaterialExpressionAdd, uvp, off, 7)
    SD, CD = unreal.SceneTextureId.PPI_SCENE_DEPTH, unreal.SceneTextureId.PPI_CUSTOM_DEPTH
    dC, dL, dR, cC = g.r_of(SD, uvp, 8), g.r_of(SD, uvL, 8), g.r_of(SD, uvR, 8), g.r_of(CD, uvp, 8)
    ad = g.n(unreal.MaterialExpressionAbs, 11); g.c(g.op(unreal.MaterialExpressionSubtract, cC, dC, 10), "", ad, "")
    chm = g.n(unreal.MaterialExpressionOneMinus, 12); g.c(g.op(unreal.MaterialExpressionDivide, ad, g.k(2.0, 11), 11), "", chm, "")
    chs = g.n(unreal.MaterialExpressionSaturate, 13); g.c(chm, "", chs, "")
    def edge(dN):
        d = g.op(unreal.MaterialExpressionSubtract, g.op(unreal.MaterialExpressionSubtract, dN, dC, 10), g.sp("RimDepthThreshold", R.get("depth_threshold", 30.0)), 11)
        s = g.n(unreal.MaterialExpressionSaturate, 13); g.c(g.op(unreal.MaterialExpressionDivide, d, g.sp("RimDepthSoft", R.get("depth_soft", 20.0)), 12), "", s, ""); return s
    rim = g.op(unreal.MaterialExpressionAdd, g.op(unreal.MaterialExpressionMultiply, edge(dL), g.vp("RimColorL", R.get("color_left", [1, 1, 1])), 14),
               g.op(unreal.MaterialExpressionMultiply, edge(dR), g.vp("RimColorR", R.get("color_right", [1, 1, 1])), 14), 15)
    rim = g.op(unreal.MaterialExpressionMultiply, g.op(unreal.MaterialExpressionMultiply, rim, chs, 16), g.sp("RimStrength", R.get("strength", 0.8)), 17)
    sc = g.n(unreal.MaterialExpressionSceneTexture, 16, scene_texture_id=unreal.SceneTextureId.PPI_POST_PROCESS_INPUT0); g.c(uvp, "", sc, "UVs")
    scr = g.n(unreal.MaterialExpressionComponentMask, 17, r=True, g=True, b=True, a=False); g.c(sc, "Color", scr, "")
    if not MEL.connect_material_property(g.op(unreal.MaterialExpressionAdd, scr, rim, 18), "", unreal.MaterialProperty.MP_EMISSIVE_COLOR):
        report.error("边缘光材质接到自发光失败")
    return m


def build_matte_material(path, M, report):
    """白 = 角色可见像素（Custom Depth ≈ Scene Depth，且 Custom Depth < far）"""
    m = _new_pp_material(path, unreal.MaterialDomain.MD_POST_PROCESS, unreal.BlendableLocation.BL_SCENE_COLOR_AFTER_TONEMAPPING, report); g = _G(m, report)
    cd, sd = g.r_of(unreal.SceneTextureId.PPI_CUSTOM_DEPTH, None, 0), g.r_of(unreal.SceneTextureId.PPI_SCENE_DEPTH, None, 0)
    ab = g.n(unreal.MaterialExpressionAbs, 3); g.c(g.op(unreal.MaterialExpressionSubtract, cd, sd, 2), "", ab, "")
    om = g.n(unreal.MaterialExpressionOneMinus, 5); g.c(g.op(unreal.MaterialExpressionDivide, ab, g.k(M.get("tolerance_cm", 2.0), 3), 4), "", om, "")
    sa = g.n(unreal.MaterialExpressionSaturate, 6); g.c(om, "", sa, "")
    fm = g.n(unreal.MaterialExpressionSaturate, 4); g.c(g.op(unreal.MaterialExpressionSubtract, g.k(M.get("far_cm", 100000.0), 2), cd, 3), "", fm, "")
    if not MEL.connect_material_property(g.op(unreal.MaterialExpressionMultiply, sa, fm, 7), "", unreal.MaterialProperty.MP_EMISSIVE_COLOR):
        report.error("遮罩材质接到自发光失败")
    return m


def build_contact_material(path, C, report):
    m = _new_pp_material(path, unreal.MaterialDomain.MD_DEFERRED_DECAL, None, report); g = _G(m, report)
    # Deferred Decal 使用 AlphaComposite（黑色 + 预乘 Alpha 实现柔和压暗）；Translucent 是否可用本项目未验证，
    # 不要据此断言 5.8 的行为——以 UE 5.8 实测为准。
    m.set_editor_property("blend_mode", unreal.BlendMode.BLEND_ALPHA_COMPOSITE)
    dst = g.n(unreal.MaterialExpressionDistance, 1)
    g.c(g.n(unreal.MaterialExpressionTextureCoordinate, 0), "", dst, "A"); g.c(g.n(unreal.MaterialExpressionConstant2Vector, 0, r=0.5, g=0.5), "", dst, "B")
    om = g.n(unreal.MaterialExpressionOneMinus, 3); g.c(g.op(unreal.MaterialExpressionMultiply, dst, g.k(2.0, 1), 2), "", om, "")
    sat = g.n(unreal.MaterialExpressionSaturate, 4); g.c(om, "", sat, "")
    pw = g.n(unreal.MaterialExpressionPower, 5); g.c(sat, "", pw, "Base"); g.c(g.sp("Falloff", C.get("falloff", 1.6)), "", pw, "Exp")
    for src, prop in ((g.n(unreal.MaterialExpressionConstant3Vector, 6, constant=unreal.LinearColor(0, 0, 0, 1)), unreal.MaterialProperty.MP_BASE_COLOR),
                      (g.op(unreal.MaterialExpressionMultiply, pw, g.sp("Strength", C.get("strength", 0.35)), 6), unreal.MaterialProperty.MP_OPACITY),
                      (g.k(0.0, 6), unreal.MaterialProperty.MP_SPECULAR), (g.k(1.0, 6), unreal.MaterialProperty.MP_ROUGHNESS)):
        if not MEL.connect_material_property(src, "", prop): report.error(f"接地影材质接到 {prop} 失败")
    return m


def _compile(m, report):
    """True 仅当 recompile_material 明确返回空错误列表；其余情况（错误/异常/无法判断）都不写构图签名"""
    ok = check_recompile(lambda: MEL.recompile_material(m), m.get_name(), report)
    EAL.save_loaded_asset(m, False)
    return ok


_GRAPH_COMMON = [_new_pp_material, _G]
_GRAPH_BUILDERS = {
    "rim": [build_rim_material],
    "matte": [build_matte_material],
    "contact_shadow": [build_contact_material],
    "rim_animated": [postplus.build_rim_animated, postplus.RIM_CODE],      # UE 5.8 扩展
}

# File-level signatures written by phase 1 and the cloud phase-2 implementation.
# The material-builder portion did not change between these revisions (verified
# with git diff); recognizing only these exact digests makes the migration
# narrow and deterministic.  Unknown signatures still rebuild normally.
_LEGACY_GRAPH_CODE = [
    # Git stores LF, while the UE workstation checks these files out as CRLF
    # (core.autocrlf=true).  Phase 1 hashed the local bytes, so both exact
    # newline representations are valid historical signatures.
    [("post.py", "21878d630ad04e6388c90c5603dc88472bb5effb"), ("matgraph.py", "ea73048322f43aef209abd85fa68d8cd46529f78")],
    [("post.py", "8f00397f19faa4bd8bf653b077f2b1d9e84434c8"), ("matgraph.py", "b719248ba958235c4e02f617780ba91049e56f21")],
    [("post.py", "9dd1d0278cbc77a95c5cd50e9925b65dd632a857"), ("matgraph.py", "b658269c52049e34d1e0469ca01e6994aabbe7b2")],
    [("post.py", "5005f85bef4d7a63cfafda7b1e6c8c4135f80928"), ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb")],
    [("post.py", "e2d854cdb58b097206cfbf76aa5e923666358e71"), ("matgraph.py", "b658269c52049e34d1e0469ca01e6994aabbe7b2")],
    [("post.py", "523e688311b7d4f2e3a3a217fbf8d411fb9ecc5a"), ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb")],
    [("post.py", "9c2ef77b30036d7f4411d2a179dd11dc73ecfabe"), ("matgraph.py", "b658269c52049e34d1e0469ca01e6994aabbe7b2")],
    [("post.py", "6a89d20c74ccaf1b9fffdb3feb59f0765962e16b"), ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb")],
]


def _scoped_graph_signature(kind, params):
    return graph_signature_objects(kind, params, _GRAPH_COMMON + _GRAPH_BUILDERS.get(kind, []))


def _legacy_signatures(kind, params):
    return {graph_signature_digests(kind, params, code) for code in _LEGACY_GRAPH_CODE}


def _graph_state(path, kind, params):
    """Return ``(new_signature, existing_asset, state)`` for plan and apply.

    state is missing/current/legacy/stale.  Reading metadata is safe in Dry Run;
    only apply performs the one-time legacy metadata upgrade.
    """
    sig = _scoped_graph_signature(kind, params)
    if not EAL.does_asset_exist(path):
        return sig, None, "missing"
    asset = unreal.load_asset(path)
    try:
        old_sig = EAL.get_metadata_tag(asset, GRAPH_TAG)
    except Exception:
        old_sig = None
    if asset is not None and old_sig == sig:
        return sig, asset, "current"
    if asset is not None and old_sig in _legacy_signatures(kind, params):
        return sig, asset, "legacy"
    return sig, asset, "stale"


def _graph_plan_text(path, kind, params):
    state = _graph_state(path, kind, params)[2]
    return {
        "missing": "新建并编译",
        "current": "精确签名一致，复用",
        "legacy": "构图代码未变，复用并升级旧签名",
        "stale": "签名未知或构图已变，重建并编译",
    }[state]


def _material(path, kind, params, builder, report):
    """构图签名未变 → 直接用现有材质（不清空重建、不重编译）；否则重建 + 编译，成功后写入签名。返回 (材质, 是否可用)"""
    sig, m, state = _graph_state(path, kind, params)
    if state == "current":
        report.info(f"{m.get_name()}：构图签名未变，跳过重建")
        return m, True
    # One-time migration from the old whole-file signature.  Only exact known
    # signatures are accepted; an unknown/missing tag follows the rebuild path.
    if state == "legacy":
        report.info(f"{m.get_name()}：构图代码未变，将旧文件级签名升级为精确签名，跳过重建")
        mark_graph(m, sig, report)
        return m, True
    m = builder(path, params, report)
    ok = _compile(m, report)
    if ok:
        mark_graph(m, sig, report)
    report.touch(m)
    return m, ok


def _rim_kind(cfg, R):
    """没用扩展 → 原来的种类和参数（签名不变）；用了 → 颜色从参数集读，镜头表和拍子不影响构图，不进签名"""
    if not postplus.rim_animated(R): return "rim", R
    skip = ("shots", "pulse", "color_left", "color_right", "strength")
    return "rim_animated", dict({k: v for k, v in R.items() if k not in skip}, _mpc=postplus.post_mpc_path(cfg))


def _resolve_ground(cfg, C, char, report):
    """按项目 [ground] 的明确模式确定地面；指定 Actor 匹配不到/匹配多个 → 计划阶段报错，不猜。
    返回 dict(mode, ...)；配置有错或 mode=off 返回 mode 对应的 dict（off）或 None（有错）"""
    g, errs = validate_ground(cfg.get("ground"), bool(C.get("enabled")))
    for e in errs:
        report.error(e)
    if errs or g.get("mode") is None:
        return None
    if g["mode"] == "actor":
        hits = find_actors(g["actor"])
        msg = check_unique(len(hits), g["actor"])
        if msg:
            report.error(msg); return None
        o, e = hits[0].get_actor_bounds(False)
        g["floor_actor"] = hits[0]; g["z"] = o.z + e.z
        report.info(f"地面：指定 Actor {hits[0].get_actor_label()}（表面 Z={g['z']:.1f}）")
    elif g["mode"] == "fixed_height":
        report.info(f"地面：固定高度 Z={g['z']:.1f}")
    elif g["mode"] == "trace":
        capability(report, "SystemLibrary.line_trace_single", "接地影逐帧向下射线")
        ch = TRACE_CHANNELS[str(g["channel"]).lower()]
        capability(report, f"TraceTypeQuery.{ch}", f"射线通道 {g['channel']}")
        # 计划阶段只读探测：在角色当前位置向下射一次，验证 API 返回形态和碰撞
        if char is not None:
            p = char.get_actor_location()
            res = _trace_down(g, char, p.x, p.y, p.z, report)
            if res is None:
                report.error("接地影射线探测没有命中：角色脚下没有可碰撞的地面（或 API 返回形态不符）")
            else:
                report.info(f"地面：逐帧射线（通道 {g['channel']}，探测命中 Z={res:.1f}）")
    else:
        report.info("地面：mode = off，接地影关闭（场景里已有的受管贴花不会被自动删除）")
    return g


def _trace_ignore_actors(g, char):
    """Build the trace exclusion list once per normalized ground config."""
    # A song can need thousands of samples.  Build this list once per post run;
    # enumerating every level actor before every ray made trace mode O(frames ×
    # actors), which is especially painful in Kitbash maps.
    ignore = g.get("_trace_ignore_actors")
    if ignore is None:
        ignore = [char] if char is not None else []
        rx = g.get("exclude_label_regex")
        if rx:
            ignore += [a for a in EAS.get_all_level_actors() if re.search(rx, a.get_actor_label())]
        g["_trace_ignore_actors"] = ignore
    return ignore


def _trace_down(g, char, x, y, z_ref, report):
    """从 (x, y, z_ref + start_above) 向下射线；返回命中点 Z 或 None（未命中/无法解析，不猜）"""
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    ignore = _trace_ignore_actors(g, char)
    start = unreal.Vector(x, y, z_ref + float(g["start_above_cm"]))
    end = unreal.Vector(x, y, z_ref + float(g["start_above_cm"]) - float(g["max_distance_cm"]))
    try:
        res = unreal.SystemLibrary.line_trace_single(
            world, start, end, getattr(unreal.TraceTypeQuery, TRACE_CHANNELS[str(g["channel"]).lower()]),
            bool(g["complex"]), ignore, unreal.DrawDebugTrace.NONE, True)
    except Exception as e:
        report.error(f"line_trace_single 调用失败：{type(e).__name__}: {e}")
        return None
    ok, pt, _actor = parse_hit(res)
    return pt[2] if ok else None


def bake_contact_shadow(cfg, C, char, mat, seq, feet, ground, existing, L, report):
    """接地影贴花：已有同名 DecalActor 原地复用（Actor 与绑定身份不变），只替换它的变换轨道"""
    fr = cfg.require("timing.frame_range"); stride = int(C.get("stride", 2))
    frames = sorted(set(list(range(fr[0], fr[1], stride)) + [fr[1] - 1]))
    data = sample_bones(cfg, seq, char, feet, frames, report, "feet")
    if data is None:
        report.raise_if_errors("接地影")
    # 每个采样帧的地面高度：固定 / 指定 Actor 是常数；trace 逐帧射线，未命中即错误
    if ground["mode"] == "trace":
        zs_ref = {f: min(data[f][b][2] for b in feet) for f in data}
        gz = {f: _trace_down(ground, char, sum(data[f][b][0] for b in feet) / len(feet),
                             sum(data[f][b][1] for b in feet) / len(feet), zs_ref[f], report) for f in data}
        errs, warns = trace_summary(sorted(data), gz, float(ground["max_jump_cm"]))
        for w in warns: report.warn(w)
        for e in errs: report.error(e)
        report.raise_if_errors("接地影（地面射线）")
    else:
        gz = {f: ground["z"] for f in data}
    floor_z = gz[min(gz)]
    label = C.get("label", "MMDKit_ContactShadow")
    dec, _new = reuse_or_spawn(L, seq, existing,
                               lambda: EAS.spawn_actor_from_class(unreal.DecalActor, unreal.Vector(0, 0, floor_z), unreal.Rotator(0, -90, 0)),
                               label, "接地影贴花", report)
    dec.decal.set_editor_property("decal_material", mat)
    R = float(C.get("radius", 40.0))
    dec.decal.set_editor_property("decal_size", unreal.Vector(30.0, R, R))
    char.skeletal_mesh_component.set_editor_property("receives_decals", False)
    if ground.get("floor_actor") is not None:
        fc = ground["floor_actor"].get_component_by_class(unreal.StaticMeshComponent)
        if fc: fc.set_editor_property("receives_decals", True)
    zs = sorted(min(v[b][2] for b in feet) for v in data.values())
    rest = zs[len(zs) // 20]
    b = ensure_binding(L, seq, dec, report, f"接地影 {label}")
    if b is None:
        report.raise_if_errors("接地影（绑定）")
    tr = replace_tracks(L, b, lambda t: isinstance(t, unreal.MovieScene3DTransformTrack),
                        lambda: b.add_track(unreal.MovieScene3DTransformTrack), f"接地影 {label} 变换")
    sec = tr.add_section(); sec.set_range(fr[0], fr[1])
    ch = sec.get_all_channels()
    for i, v in ((3, 0.0), (4, -90.0), (5, 0.0), (6, 1.0)): ch[i].add_key(unreal.FrameNumber(fr[0]), v)
    lf, ms = float(C.get("lift_fade", 40.0)), float(C.get("min_scale", 0.45))
    for f in sorted(data):
        v = data[f]
        x = sum(v[b_][0] for b_ in feet) / len(feet); y = sum(v[b_][1] for b_ in feet) / len(feet)
        h = max(0.0, min(v[b_][2] for b_ in feet) - rest); s = 1.0 - (1.0 - ms) * min(1.0, h / lf)
        fn = unreal.FrameNumber(f)
        for i, val in ((0, x), (1, y), (2, gz[f]), (7, s), (8, s)): ch[i].add_key(fn, val, interpolation=LIN)
    report.touch(seq)
    report.info(f"接地影：{len(data)} 个关键帧，地面模式 {ground['mode']}，Z 范围 {min(gz.values()):.1f}～{max(gz.values()):.1f}")


def _enabled(v):
    return isinstance(v, dict) and v.get("enabled", True) and v.get("method", "x") != "off" and v.get("mode", "x") != "off"


def plan(cfg, report):
    """只读计划（Dry Run 也完整执行）：对象定位、API 能力、自定义深度、接地影的地面/骨骼/动画段/抽帧验证。
    尚未覆盖（第二批）：材质图本身的编译检查要在临时材质上完成，目前只能在执行阶段发现"""
    load_managed_world_partition_actors(cfg, report)
    P = cfg.style.get("post", {})
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor)
    pv = cfg.get("actors.post_volume")
    ppv = None
    if not pv:
        report.error("项目配置缺少 actors.post_volume（后期盒子的标签）")
    else:
        ppv = find_actor(pv, report, "后期盒子", unreal.PostProcessVolume)
    report.info("后期计划：" + "，".join(f"{k}={('开' if _enabled(v) else '关') if isinstance(v, dict) else v}" for k, v in P.items()))
    ex, bl = P.get("exposure", {}), P.get("bloom", {})
    R, M, C = P.get("rim", {}), P.get("matte", {}), P.get("contact_shadow", {})
    if ex.get("method") == "manual": capability(report, "AutoExposureMethod.AEM_MANUAL", "手动曝光")
    if ex.get("method") == "histogram": capability(report, "AutoExposureMethod.AEM_HISTOGRAM", "直方图曝光")
    if ex.get("method") == "basic": capability(report, "AutoExposureMethod.AEM_BASIC", "基础曝光")
    if bl.get("method") == "standard": capability(report, "BloomMethod.BM_SOG", "标准泛光")
    if bl.get("method") == "convolution":
        capability(report, "BloomMethod.BM_FFT", "卷积泛光")
        if not cfg.get("paths.kit_dir"): report.error("卷积泛光需要 paths.kit_dir（存放生成的 EXR）")
        if not cfg.get("ue.texture_dir"): report.error("卷积泛光需要 ue.texture_dir")
    if R.get("enabled") or M.get("enabled"):
        capability(report, "MaterialDomain.MD_POST_PROCESS", "后期材质")
        if (cvar_int("r.CustomDepth") or 0) < 1:
            report.error("r.CustomDepth 没开：项目设置 → 渲染 → 自定义深度-模板通道 = 启用（边缘光/遮罩依赖它）")
    if ppv is not None and not ppv.get_editor_property("unbound"):
        report.warn(f"{ppv.get_actor_label()} 不是「无限范围」：镜头出了盒子范围就没有这些后期")
    seq = feet = floor = None
    G = P.get("grade") or {}
    animated = (R.get("enabled") and postplus.rim_animated(R)) or bool(G.get("shots"))
    if G.get("lut") and not os.path.isfile(G["lut"]): report.error(f"post.grade.lut 找不到文件 {G['lut']}")
    if animated:
        seq = unreal.load_asset(cfg.require("ue.sequence"))
        if not isinstance(seq, unreal.LevelSequence):
            report.error(f"按镜头变化的边缘光 / 调色需要序列 {cfg.get('ue.sequence')}（先跑 camera）"); seq = None
    if C.get("enabled"):
        capability(report, "MaterialDomain.MD_DEFERRED_DECAL", "接地影贴花材质")
        capability(report, "BlendMode.BLEND_ALPHA_COMPOSITE", "接地影贴花混合模式")
        seq = unreal.load_asset(cfg.require("ue.sequence"))
        if not isinstance(seq, unreal.LevelSequence):
            report.error(f"接地影需要序列 {cfg.get('ue.sequence')}（先跑 camera）"); seq = None
        floor = _resolve_ground(cfg, C, char, report)
        if floor is not None and floor["mode"] == "off":
            C = dict(C, enabled=False)                  # 地面 off = 本次不做接地影
        if char is not None and C.get("enabled"):
            feet = pick_bone_set(char, cfg.get("bones.feet", []), report, "脚踝骨骼")
        if char is not None and seq is not None and feet is not None and C.get("enabled"):
            fr = cfg.require("timing.frame_range"); stride = int(C.get("stride", 2))
            frames = sorted(set(list(range(fr[0], fr[1], stride)) + [fr[1] - 1]))
            if sample_bones(cfg, seq, char, feet, frames, report, "feet", verify_only=True) is None and not report.errors:
                report.error("接地影：骨骼采样验证失败")
    decal = None
    if C.get("enabled"):
        label = C.get("label", "MMDKit_ContactShadow")
        hits = [a for a in EAS.get_all_level_actors() if a.get_actor_label() == label]
        bad = [a for a in hits if not isinstance(a, unreal.DecalActor)]
        if bad:
            report.error(f"场景里已有同名但不是贴花的对象 {label}（{type(bad[0]).__name__}），改名后再运行（不会自动删除）")
        elif len(hits) > 1:
            report.error(f"接地影 {label}：场景里有 {len(hits)} 个同名贴花（不会自动删除）")
        elif hits:
            decal = hits[0]
            if seq is not None and len(bindings_for_actor(seq, decal)) > 1:
                report.error(f"接地影 {label}：序列里有多个绑定，请先清理（不会自动删除）")
    mdir = cfg.require("ue.material_dir")
    if ppv is not None:
        report.plan(f"修改后期盒子 {ppv.get_actor_label()}（曝光/泛光/色差/动态模糊/后期材质）")
    if bl.get("method") == "convolution":
        report.plan(f"生成并导入卷积泛光核 → {cfg.get('ue.texture_dir')}")
    if R.get("enabled"):
        path = f"{mdir}/{R.get('material', 'M_MMDKit_RimPP')}"
        report.plan(f"后期材质 {path}：{_graph_plan_text(path, *_rim_kind(cfg, R))}")
    if M.get("enabled"):
        path = f"{mdir}/{M.get('material', 'M_MMDKit_Matte')}"
        report.plan(f"遮罩材质 {path}：{_graph_plan_text(path, 'matte', M)}")
    if C.get("enabled"):
        path = f"{mdir}/{C.get('material', 'M_MMDKit_ContactShadow')}"
        report.plan(f"接地影材质 {path}：{_graph_plan_text(path, 'contact_shadow', C)}；{'原地复用' if decal else '新建'}贴花 {C.get('label', 'MMDKit_ContactShadow')}，替换它的变换轨道"
                    + (f"（地面模式 {floor['mode']}）" if floor else ""))
    return dict(P=P, C=C, char=char, ppv=ppv, seq=seq, feet=feet, floor=floor, mdir=mdir, decal=decal, animated=animated)


def apply(cfg, p, report):
    ensure_writable(cfg, report)
    P, char, ppv, mdir = p["P"], p["char"], p["ppv"], p["mdir"]
    with Ledger(report, "后期") as L:
        report.action(f"修改后期盒子 {ppv.get_actor_label()}")
        pp = ppv.get_editor_property("settings")
        if "fringe" in P: _pp_set(pp, "scene_fringe_intensity", float(P["fringe"]), report)
        if "motion_blur_amount" in P: _pp_set(pp, "motion_blur_amount", float(P["motion_blur_amount"]), report)
        postplus.static_settings(cfg, P, pp, _pp_set, report)
        ex = P.get("exposure", {})
        if ex.get("method") == "manual":
            _pp_set(pp, "auto_exposure_method", unreal.AutoExposureMethod.AEM_MANUAL, report)
            _pp_set(pp, "auto_exposure_bias", float(ex.get("bias", 0.0)), report)
        elif ex.get("method") in ("histogram", "basic"):
            _pp_set(pp, "auto_exposure_method", unreal.AutoExposureMethod.AEM_HISTOGRAM if ex["method"] == "histogram" else unreal.AutoExposureMethod.AEM_BASIC, report)
            if "bias" in ex: _pp_set(pp, "auto_exposure_bias", float(ex["bias"]), report)
        bl = P.get("bloom", {})
        if bl.get("method") == "off":
            _pp_set(pp, "bloom_intensity", 0.0, report)
        elif bl.get("method") == "standard":
            _pp_set(pp, "bloom_method", unreal.BloomMethod.BM_SOG, report)
            _pp_set(pp, "bloom_intensity", float(bl.get("intensity", 0.675)), report)
            _pp_set(pp, "bloom_threshold", float(bl.get("threshold", -1.0)), report)
        elif bl.get("method") == "convolution":
            k = bl.get("kernel", {}); n = int(k.get("size", 512))
            kit = cfg.require("paths.kit_dir"); os.makedirs(kit, exist_ok=True)
            name = "T_" + cfg.get("ue.asset_prefix", "MMD") + "_BloomKernel"
            f = os.path.join(kit, name + ".exr")
            write_exr(f, n, make_kernel(n, k.get("diffusion", 0.01), k.get("diff_radius", 0.02), k.get("star", 0.0),
                                        k.get("star_length", 0.05), k.get("star_angle", 0.0), k.get("star_rays", 4)))
            tex = import_files([(name, f)], cfg.require("ue.texture_dir"), report)[name]
            if tex:
                tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_HDR)
                tex.set_editor_property("srgb", False)
                tex.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS)
                tex.set_editor_property("never_stream", True); save(tex); report.touch(tex)
                _pp_set(pp, "bloom_method", unreal.BloomMethod.BM_FFT, report)
                _pp_set(pp, "bloom_convolution_texture", tex, report)
                _pp_set(pp, "bloom_convolution_size", float(bl.get("convolution_size", 1.0)), report)
                _pp_set(pp, "bloom_convolution_center_uv", unreal.Vector2D(0.5, 0.5), report)
                _pp_set(pp, "bloom_intensity", float(bl.get("intensity", 1.0)), report)
                _pp_set(pp, "bloom_threshold", float(bl.get("threshold", -1.0)), report)
        R, M, C = P.get("rim", {}), P.get("matte", {}), P.get("contact_shadow", {})
        smc = char.skeletal_mesh_component
        if R.get("enabled") or M.get("enabled"):
            set_prop(smc, "render_custom_depth", True, report)
        wb = pp.get_editor_property("weighted_blendables")
        arr = list(wb.get_editor_property("array"))
        if R.get("enabled"):
            kind, par = _rim_kind(cfg, R)
            if kind == "rim_animated": postplus.post_mpc(cfg, R, report)
            rm, _ok = _material(f"{mdir}/{R.get('material', 'M_MMDKit_RimPP')}", kind, par, postplus.build_rim_animated if kind == "rim_animated" else build_rim_material, report)
            arr = [b for b in arr if not (b.get_editor_property("object") and b.get_editor_property("object").get_name() == rm.get_name())]
            b = unreal.WeightedBlendable(); b.set_editor_property("weight", 1.0); b.set_editor_property("object", rm); arr.append(b)
        wb.set_editor_property("array", arr); pp.set_editor_property("weighted_blendables", wb)
        ppv.set_editor_property("settings", pp)
        if p["seq"] is not None and p["animated"]:
            fr = cfg.require("timing.frame_range")
            if R.get("enabled") and postplus.rim_animated(R): postplus.rim_tracks(cfg, L, p["seq"], R, fr, report)
            postplus.grade_tracks(L, p["seq"], ppv, P.get("grade") or {}, fr, report)
        if M.get("enabled"):
            mm, _ok = _material(f"{mdir}/{M.get('material', 'M_MMDKit_Matte')}", "matte", M, build_matte_material, report)
        C = p["C"]
        if C.get("enabled"):
            cm, ok = _material(f"{mdir}/{C.get('material', 'M_MMDKit_ContactShadow')}", "contact_shadow", C, build_contact_material, report)
            if ok:
                bake_contact_shadow(cfg, C, char, cm, p["seq"], p["feet"], p["floor"], p["decal"], L, report)
        report.raise_if_errors("后期（执行）")
    refresh_sequencer()
    if p["seq"] is not None and (p["C"].get("enabled") or p["animated"]):
        report.action("保存序列"); EAL.save_loaded_asset(p["seq"])
    save_current_level(report)


def run(cfg, report, dry_run):
    p = plan(cfg, report)
    report.raise_if_errors("后期（计划）")
    if dry_run:
        return
    apply(cfg, p, report)
