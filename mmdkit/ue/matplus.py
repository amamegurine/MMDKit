# mmdkit/ue/matplus.py — UE 5.8 材质扩展：在 materials.py 建好的母材质上再接几个节点
# 单独一个文件：不改 build_toon_master / build_slab_master 的源码，没用到扩展的旧材质构图签名不变、不会重建。
# 名字、默认值和检查见 mmdkit/ue58.py；依据 docs/ue58_features.md。
import os

import unreal

from ..image import write_png
from ..importsig import fingerprint
from ..patterns import hatch, noise, gobo, detail
from ..ue58 import SLAB, is_plus, slab_features, toon_extras
from .base import EAL, MEL, import_files, save, set_input_sig
from .matgraph import Graph, compile_and_check


class _Low(dict):
    """新节点排在原图下方"""
    def get(self, k, d=None): return super().get(k, 4200)


def _graph(m, report):
    g = Graph(m, report, {}); g.y = _Low(); return g


def pattern_texture(cfg, name, make, spec, report):
    """生成 PNG → 导入成线性、不压缩、带 mip 的贴图；内容指纹没变就跳过"""
    kit = cfg.require("paths.kit_dir"); os.makedirs(kit, exist_ok=True)
    f = os.path.join(kit, name + ".png"); px = make()
    n = int(round(len(px) ** 0.5)); write_png(f, n, n, px)
    CS = unreal.TextureCompressionSettings.TC_VECTOR_DISPLACEMENTMAP       # RGBA8，不压缩，四个通道都要准
    ok = lambda _n, t: t.get_editor_property("compression_settings") == CS and not t.get_editor_property("srgb")
    sig = fingerprint([f], dict(spec=spec, v=1)); hit = {}
    t = import_files([(name, f)], cfg.require("ue.texture_dir"), report, {name: sig}, ok, hit)[name]
    if t is None: report.error(f"图案 {name} 导入失败"); return None
    if name not in hit:
        t.set_editor_property("srgb", False); t.set_editor_property("compression_settings", CS); t.set_editor_property("never_stream", True)
        set_input_sig(t, sig, report); save(t)
    return t


def extend_toon_profile(cfg, master, tp, report):
    """排线、明暗边缘扰动、薄处透光写进 Toon Profile；风格里没写的恢复成引擎默认值"""
    if tp is None: return
    x = toon_extras(master["toon"]); s = tp.get_editor_property("settings"); d = unreal.ToonProfileStruct(); pre = cfg.get("ue.asset_prefix", "MMD")
    want = {k: d.get_editor_property(k) for k in ("diffuse_ramp_offset_texture", "diffuse_ramp_offset_strength", "diffuse_ramp_offset_size", "shadow_hatching_pattern_texture",
                                                  "shadow_hatching_pattern_size", "shadow_hatching_pattern_strength", "shadow_extinction_coefficient")}
    if "hatch" in x:
        h = x["hatch"]; k = h.get("pattern", "lines"); n = int(h.get("lines", 4))
        want["shadow_hatching_pattern_texture"] = pattern_texture(cfg, f"T_{pre}_Hatch_{k}_{n}", lambda: hatch(k, 128, n), [k, n], report)
        want["shadow_hatching_pattern_size"], want["shadow_hatching_pattern_strength"] = float(h.get("size", 12)), float(h.get("strength", 1.0))
    if "edge_noise" in x:
        e = x["edge_noise"]; sd = int(e.get("seed", 1))
        want["diffuse_ramp_offset_texture"] = pattern_texture(cfg, f"T_{pre}_EdgeNoise_{sd}", lambda: noise(128, 8, 3, sd), [sd], report)
        want["diffuse_ramp_offset_size"], want["diffuse_ramp_offset_strength"] = float(e.get("size", 6)), float(e.get("strength", 0.06))
    if "shadow_extinction" in x: want["shadow_extinction_coefficient"] = float(x["shadow_extinction"])
    same = lambda a, b: abs(a - b) < 1e-5 if isinstance(b, float) else a == b
    diff = [k for k, v in want.items() if not same(s.get_editor_property(k), v)]
    if diff:
        for k in diff: s.set_editor_property(k, want[k])
        tp.set_editor_property("settings", s); report.action(f"保存 Toon Profile {tp.get_name()}（扩展：{diff}）"); save(tp)


def _detail(m, g, node, names, pin, tex):
    """细节法线叠在原法线上，细节起伏叠在粗糙度上"""
    order = list(names); O = unreal.CustomMaterialOutputType; P = lambda k: g.scalar(k, SLAB["detail"][k], "UE58")
    uv = g.op(unreal.MaterialExpressionMultiply, g.n(unreal.MaterialExpressionTextureCoordinate, 7), "", P("DetailScale"), "", 8)
    t = g.n(unreal.MaterialExpressionTextureSampleParameter2D, 9, parameter_name="DetailTex", group="UE58", texture=tex, sampler_type=unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR); g.c(uv, "", t, "UVs")
    nrm, rgh = _source(m, node, order.index("normal")), _source(m, node, order.index("roughness"))
    if nrm is None: nrm = g.n(unreal.MaterialExpressionConstant3Vector, 9, constant=unreal.LinearColor(0, 0, 1, 1))
    pin("normal", _custom(g, 10, "return normalize(float3(N.xy+(D.xy*2.0-1.0)*S, N.z));", O.CMOT_FLOAT3, [("N", nrm, ""), ("D", t, "RGB"), ("S", P("DetailNormal"), "")]))
    if rgh is not None: pin("roughness", _custom(g, 10, "return saturate(R+(D.z*2.0-1.0)*S);", O.CMOT_FLOAT1, [("R", rgh, ""), ("D", t, "RGB"), ("S", P("DetailRough"), "")]))


def decorate_toon(m, master, report, detail_tex=None):
    """给 Toon BSDF 接上织纹和 Pattern UVs：screen = 贴着画面（漫画网点），mesh = 贴着模型 UV"""
    x = toon_extras(master["toon"]); dt = bool(master["features"].get("detail")) and detail_tex is not None
    if not ("hatch" in x or "edge_noise" in x or dt): return
    g = _graph(m, report); bsdf = MEL.get_material_property_input_node(m, unreal.MaterialProperty.MP_FRONT_MATERIAL)
    pin, names = g.pins(bsdf, "Toon BSDF")
    if dt: _detail(m, g, bsdf, names, pin, detail_tex)
    if not ("hatch" in x or "edge_noise" in x): return
    if x.get("pattern_uv", "screen") == "mesh":
        pin("patternuvs", g.n(unreal.MaterialExpressionTextureCoordinate, 9)); return
    sp, vs = g.n(unreal.MaterialExpressionScreenPosition, 7), g.n(unreal.MaterialExpressionViewSize, 7)
    cu = g.n(unreal.MaterialExpressionCustom, 9); cu.set_editor_property("code", "return frac(UV * float2(VS.x / VS.y, 1.0));"); cu.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT2)
    ins = []
    for nm in ("UV", "VS"): i = unreal.CustomInput(); i.set_editor_property("input_name", nm); ins.append(i)
    cu.set_editor_property("inputs", ins); g.c(sp, "ViewportUV", cu, "UV"); g.c(vs, "", cu, "VS"); pin("patternuvs", cu)


def detail_texture(cfg, master, report):
    k = master["features"].get("detail") if master["master"] in ("slab", "toon") else None
    return pattern_texture(cfg, f"T_{cfg.get('ue.asset_prefix', 'MMD')}_Detail_{k}", lambda: detail(k), [k], report) if k else None


def _source(m, node, idx):
    """节点第 idx 个输入现在接着谁（没接 = None）。工具包的构图都从 0 号输出接过来"""
    return list(MEL.get_inputs_for_material_expression(m, node))[idx]


def _custom(g, col, code, out, ins):
    cu = g.n(unreal.MaterialExpressionCustom, col); cu.set_editor_property("code", code); cu.set_editor_property("output_type", out); a = []
    for nm, _s, _o in ins: i = unreal.CustomInput(); i.set_editor_property("input_name", nm); a.append(i)
    cu.set_editor_property("inputs", a)
    for nm, src, o in ins: g.c(src, o, cu, nm)
    return cu


def decorate_slab(m, master, report, detail_tex=None):
    on = slab_features(master["features"])
    if not on: return
    g = _graph(m, report); FM = unreal.MaterialProperty.MP_FRONT_MATERIAL
    slab = MEL.get_material_property_input_node(m, FM); pin, names = g.pins(slab, "Slab BSDF")
    P = lambda k: g.scalar(k, next(d[k] for d in SLAB.values() if k in d), "UE58")
    order = list(names)
    if "detail" in on and detail_tex is not None: _detail(m, g, slab, names, pin, detail_tex)
    if "second_lobe" in on:
        pin("secondroughness", P("HazeRoughness")); pin("secondroughnessweight", P("HazeWeight"))
    if "glint" in on:
        off = "disabled" if "glintdensitydisabled" in names else ""
        if off: report.error(f"{m.get_name()}：r.Substrate.Glints 没开，细闪不起作用")
        pin("glintdensity" + off, P("GlintDensity"))
        pin("glintuvs" + off, g.op(unreal.MaterialExpressionMultiply, g.n(unreal.MaterialExpressionTextureCoordinate, 8), "", P("GlintScale"), "", 9))
    if "thin_film" in on:
        old = _source(m, slab, order.index("f0"))
        film = g.n(unreal.MaterialExpressionSubstrateThinFilm, 10); fp, _ = g.pins(film, "Thin Film")
        if old is not None: fp("f0", old)
        fp("thickness", P("FilmThickness")); fp("ior", P("FilmIOR")); pin("f0", film, "Specular Color"); pin("f90", film, "Edge Specular Color")
    if "coat" in on:
        top = g.n(unreal.MaterialExpressionSubstrateSlabBSDF, 11); tp, _ = g.pins(top, "清漆 Slab"); K = lambda v: g.n(unreal.MaterialExpressionConstant3Vector, 9, constant=unreal.LinearColor(v, v, v, 1))
        tp("diffusealbedo", K(0.0)); tp("f0", P("CoatF0")); tp("roughness", P("CoatRoughness")); tp("sssmfp", K(1000.0))     # 平均自由程很长 = 透明
        w = g.n(unreal.MaterialExpressionSubstrateWeight, 12); wn = list(MEL.get_material_expression_input_names(w)); wk = next((x for x in wn if "weight" in x.lower()), wn[-1])
        g.c(top, "", w, next(x for x in wn if x != wk)); g.c(P("CoatAmount"), "", w, wk)
        lay = g.n(unreal.MaterialExpressionSubstrateVerticalLayering, 13); lp, _ = g.pins(lay, "Vertical Layering"); lp("top", w); lp("bottom", slab); g.p(lay, "", FM)


def build_light_function(path, kind, report):
    from .materials import _new_material
    m = _new_material(path, report); m.set_editor_property("used_with_skeletal_mesh", False); m.set_editor_property("material_domain", unreal.MaterialDomain.MD_LIGHT_FUNCTION); g = Graph(m, report, {})
    t = g.n(unreal.MaterialExpressionTextureSampleParameter2D, 1, parameter_name="Pattern", sampler_type=unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR, texture=kind)
    cu = g.n(unreal.MaterialExpressionCustom, 0); cu.set_editor_property("code", "float a=Time*Spin*0.0174533+Angle*0.0174533; float2 p=(UV-0.5)*Tile; return float2(p.x*cos(a)-p.y*sin(a), p.x*sin(a)+p.y*cos(a))+0.5;"); cu.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT2)
    ins = []
    for nm in ("UV", "Tile", "Angle", "Spin", "Time"): i = unreal.CustomInput(); i.set_editor_property("input_name", nm); ins.append(i)
    cu.set_editor_property("inputs", ins); g.c(g.n(unreal.MaterialExpressionTextureCoordinate, 0), "", cu, "UV"); g.c(g.scalar("Tile", 1.0), "", cu, "Tile"); g.c(g.scalar("Angle", 0.0), "", cu, "Angle"); g.c(g.scalar("Spin", 0.0), "", cu, "Spin"); g.c(g.n(unreal.MaterialExpressionTime, 0), "", cu, "Time")
    g.c(cu, "", t, "UVs"); g.p(g.lerp(g.const(1.0, 3), "", t, "R", g.scalar("Strength", 1.0), "", 4), "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    return m


def light_function(cfg, label, lf, report):
    """每盏灯一个材质实例：图案、平铺、角度、转速（度/秒）、强度"""
    from .materials import _instance, _set_param, _param_names
    pre = cfg.get("ue.asset_prefix", "MMD"); mdir = cfg.require("ue.material_dir"); k = lf["pattern"]
    tex = pattern_texture(cfg, f"T_{pre}_Gobo_{k}", lambda: gobo(k), [k], report); path = f"{mdir}/M_{pre}_LightFunction"
    if tex is None: return None
    m = unreal.load_asset(path) if EAL.does_asset_exist(path) else None
    if m is None:
        m = build_light_function(path, tex, report)
        if not compile_and_check(m, report): return None
    mi = _instance(f"{cfg.require('ue.instance_dir')}/MI_LF_{label}", m, report); names = _param_names(m); _set_param(mi, "Pattern", tex, names, report)
    for key, p, d in (("tile", "Tile", 1.0), ("angle", "Angle", 0.0), ("spin", "Spin", 0.0), ("strength", "Strength", 1.0)): _set_param(mi, p, float(lf.get(key, d)), names, report)
    MEL.update_material_instance(mi); save(mi); return mi
