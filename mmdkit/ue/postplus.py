# mmdkit/ue/postplus.py — UE 5.8 后期扩展：可按镜头换色 / 跟拍子的边缘光、分区调色、LUT、镜头光斑、局部曝光
# 单独一个文件，不改 post.py 里原有的构图代码（旧材质的签名不变）。设置的名字和检查见 mmdkit/ue58.py。
import os

import unreal

from .. import shotkeys
from ..importsig import fingerprint
from ..ue58 import GRADE_OPS, GRADE_ZONES, LENS, LOCAL_EXPOSURE, film_grade_value
from .base import EAL, MEL, bindings_for_actor, import_files, load_or_create, save, set_input_sig, ticks_per_frame
from .lifecycle import ensure_binding, replace_tracks

LIN, CON = unreal.MovieSceneKeyInterpolation.LINEAR, unreal.MovieSceneKeyInterpolation.CONSTANT
RIM_CODE = """float me=saturate(1.0-abs(C0.r-D0.r)*0.5);
float l=saturate((DL.r-D0.r-Thr)/Soft), r=saturate((DR.r-D0.r-Thr)/Soft), t=saturate((DT.r-D0.r-Thr)/Soft);
return In.rgb+(L.rgb*l+R.rgb*r+0.5*(L.rgb+R.rgb)*t*Top)*me*S;"""


def rim_animated(R): return bool(R.get("shots") or R.get("pulse") or R.get("top"))
def post_mpc_path(cfg): return f"{cfg.require('ue.material_dir')}/MPC_{cfg.get('ue.asset_prefix', 'MMD')}_Post"


def post_mpc(cfg, R, report):
    path = post_mpc_path(cfg); mpc = load_or_create(path, unreal.MaterialParameterCollection, unreal.MaterialParameterCollectionFactoryNew(), report)
    vec = {str(v.get_editor_property("parameter_name")): v for v in mpc.get_editor_property("vector_parameters")}; sca = {str(v.get_editor_property("parameter_name")): v for v in mpc.get_editor_property("scalar_parameters")}
    for n, d in (("RimL", R.get("color_left", [1, 1, 1])), ("RimR", R.get("color_right", [1, 1, 1]))):
        v = vec.get(n) or unreal.CollectionVectorParameter(); v.set_editor_property("parameter_name", n); v.set_editor_property("default_value", unreal.LinearColor(*(list(d) + [1])[:4])); vec[n] = v
    v = sca.get("RimStrength") or unreal.CollectionScalarParameter(); v.set_editor_property("parameter_name", "RimStrength"); v.set_editor_property("default_value", float(R.get("strength", 0.8))); sca["RimStrength"] = v
    mpc.set_editor_property("vector_parameters", list(vec.values())); mpc.set_editor_property("scalar_parameters", list(sca.values())); save(mpc); return mpc


def build_rim_animated(path, R, report):
    """和 post.build_rim_material 同一算法（左右相邻像素的深度落差），颜色和强度改从参数集读；top > 0 时头顶也有一圈"""
    from .post import _new_pp_material, _G
    loc = unreal.BlendableLocation.BL_SCENE_COLOR_BEFORE_DOF if R.get("location", "before_dof") == "before_dof" else unreal.BlendableLocation.BL_SCENE_COLOR_AFTER_TONEMAPPING
    m = _new_pp_material(path, unreal.MaterialDomain.MD_POST_PROCESS, loc, report); g = _G(m, report); mpc = unreal.load_asset(R["_mpc"])
    T = unreal.SceneTextureId; SD = T.PPI_SCENE_DEPTH; w = float(R.get("width_px", 3.0)); cu = g.n(unreal.MaterialExpressionCustom, 6)
    cu.set_editor_property("code", RIM_CODE); cu.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT3)
    names = ["In", "C0", "D0", "DL", "DR", "DT", "L", "R", "S", "Thr", "Soft", "Top"]
    def inputs(e, ns):
        a = []
        for n in ns: i = unreal.CustomInput(); i.set_editor_property("input_name", n); a.append(i)
        e.set_editor_property("inputs", a)
    inputs(cu, names); uv, vs = g.n(unreal.MaterialExpressionScreenPosition, 0), g.n(unreal.MaterialExpressionViewSize, 0)
    def tex(n, tid, dx=None):
        t = g.n(unreal.MaterialExpressionSceneTexture, 4, scene_texture_id=tid)
        if dx is not None:
            u = g.n(unreal.MaterialExpressionCustom, 2); u.set_editor_property("code", "return UV+float2(%.4f,%.4f)*W*(VS.y/1080.0)/VS;" % dx); u.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT2)
            inputs(u, ["UV", "VS", "W"]); g.c(uv, "ViewportUV", u, "UV"); g.c(vs, "", u, "VS"); g.c(g.sp("RimWidthPx", w), "", u, "W"); g.c(u, "", t, "UVs")
        g.c(t, "Color", cu, n)
    tex("In", T.PPI_POST_PROCESS_INPUT0); tex("C0", T.PPI_CUSTOM_DEPTH); tex("D0", SD); tex("DL", SD, (-1, 0)); tex("DR", SD, (1, 0)); tex("DT", SD, (0, -1))
    for n, p in (("L", "RimL"), ("R", "RimR"), ("S", "RimStrength")): g.c(g.n(unreal.MaterialExpressionCollectionParameter, 4, collection=mpc, parameter_name=p), "", cu, n)
    g.c(g.sp("RimDepthThreshold", R.get("depth_threshold", 30.0)), "", cu, "Thr"); g.c(g.sp("RimDepthSoft", R.get("depth_soft", 20.0)), "", cu, "Soft"); g.c(g.sp("RimTop", float(R.get("top", 0.0))), "", cu, "Top")
    if not MEL.connect_material_property(cu, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR): report.error("边缘光材质接到自发光失败")
    return m


def rim_tracks(cfg, L, seq, R, fr, report):
    mpc = unreal.load_asset(post_mpc_path(cfg)); T = unreal.MovieSceneMaterialParameterCollectionTrack
    tr = replace_tracks(L, seq, lambda t: isinstance(t, T) and t.get_editor_property("mpc") == mpc, lambda: seq.add_track(T), "边缘光参数")
    tr.set_editor_property("mpc", mpc); s = tr.add_section(); s.set_range(fr[0], fr[1]); k = ticks_per_frame(seq); sh = R.get("shots") or []       # 参数段的时间单位是 tick，不是帧
    at = lambda f: unreal.FrameNumber(int(round(f * k))); ip = lambda x: LIN if x == "linear" else CON
    for p, prop, d in (("RimL", "left", R.get("color_left", [1, 1, 1])), ("RimR", "right", R.get("color_right", [1, 1, 1]))):
        for f, v, x in shotkeys.steps(sh, prop, d, fr): s.add_color_parameter_key(p, at(f), unreal.LinearColor(*(list(v) + [1])[:4]), ip(x))
    ks = shotkeys.with_pulse(shotkeys.steps(sh, "strength", R.get("strength", 0.8), fr), R.get("pulse"), fr)
    for f, v, x in ks: s.add_scalar_parameter_key("RimStrength", at(f), v, ip(x))
    report.info(f"边缘光：{len(sh)} 段颜色，强度 {len(ks)} 个关键帧")


def _grade_items(g):
    for op in GRADE_OPS:
        if op in g: yield f"color_{op}", op, g[op]
    for z in GRADE_ZONES:
        for op in GRADE_OPS:
            if op in (g.get(z) or {}): yield f"color_{op}_{z}", op, g[z][op]


def static_settings(cfg, P, pp, setter, report):
    """分区调色、LUT、镜头、局部曝光：直接写后期盒子"""
    for k, op, v in _grade_items(P.get("grade") or {}): setter(pp, k, unreal.Vector4(*film_grade_value(v, op)), report)
    G = P.get("grade") or {}
    if G.get("lut"):
        f = G["lut"]; name = "T_" + cfg.get("ue.asset_prefix", "MMD") + "_LUT_" + os.path.splitext(os.path.basename(f))[0]; sig = fingerprint([f], dict(v=1)); hit = {}
        t = import_files([(name, f)], cfg.require("ue.texture_dir"), report, {name: sig}, lambda n, a: not a.get_editor_property("srgb"), hit)[name]
        if t:
            if name not in hit: t.set_editor_property("srgb", False); t.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS); t.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_VECTOR_DISPLACEMENTMAP); set_input_sig(t, sig, report); save(t)
            setter(pp, "color_grading_lut", t, report); setter(pp, "color_grading_intensity", float(G.get("lut_intensity", 1.0)), report)
    for sec, table in (("lens", LENS), ("local_exposure", LOCAL_EXPOSURE)):
        for k, v in (P.get(sec) or {}).items(): setter(pp, table[k], unreal.LinearColor(*(list(v) + [1])[:4]) if isinstance(v, list) else float(v), report)


def _camel(k): return "".join(w.capitalize() for w in k.split("_"))


def grade_tracks(L, seq, ppv, G, fr, report):
    """按镜头调色：后期盒子 Settings.Color* 的 Vector4 轨道"""
    sh = G.get("shots") or []; items = {}
    for s in sh:
        for k, op, _v in _grade_items(s): items[k] = op
    old = lambda t: isinstance(t, unreal.MovieSceneDoubleVectorTrack) and str(t.get_property_name()).startswith("Color")
    b0 = bindings_for_actor(seq, ppv)
    if not items and not b0: return
    b = ensure_binding(L, seq, ppv, report, "后期盒子")
    if b is None: return
    for t in [t for t in b.get_tracks() if old(t)]: L.on_commit("删除旧的调色轨道", lambda t=t: b.remove_track(t))
    for k, op in items.items():
        zone = next((z for z in GRADE_ZONES if k.endswith("_" + z)), None)
        pick = lambda g: (g.get(zone) or {}).get(op) if zone else g.get(op)
        dv = pick(G); d = film_grade_value(dv if dv is not None else (0.0 if op == "offset" else 1.0), op)
        ks = shotkeys.steps([dict(start=s["start"], blend=s.get("blend", 0), **({"v": film_grade_value(pick(s), op)} if pick(s) is not None else {})) for s in sh], "v", d, fr)
        t = b.add_track(unreal.MovieSceneDoubleVectorTrack); L.created(f"调色轨道 {k}", lambda t=t: b.remove_track(t)); t.set_num_channels_used(4); t.set_property_name_and_path(_camel(k), "Settings." + _camel(k))
        s = t.add_section(); s.set_range(fr[0], fr[1]); ch = s.get_all_channels()
        for f, v, x in ks:
            for i in range(4): ch[i].add_key(unreal.FrameNumber(f), v[i], interpolation=LIN if x == "linear" else CON)
    if items: report.info(f"按镜头调色：{len(sh)} 段，{len(items)} 项")
