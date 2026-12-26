# mmdkit/ue/materials.py — 材质方案（style/resolve.py 生成）→ UE 资产
#   贴图导入 → Toon 渐变曲线 / Toon Profile → SSS Profile → MPC → 母材质（按 features 组装节点）
#   → 材质实例（参数读回核对）→ 挂到骨骼网格体（按名字对应，不默认按顺序）→ 编译检查
# 母材质节点图里的所有数值都来自方案（plan）。
import os

import unreal

from ..pmx.inventory import build_inventory
from ..style.resolve import resolve_all
from ..ramps import build_points, to_csv
from ..image import write_png
from ..graphsig import TAG as GRAPH_TAG, graph_signature_digests, graph_signature_objects
from ..importsig import fingerprint, text_fingerprint, should_skip
from ..compile_result import gate_slot_assignment
from ..material_usage import needed_usages, ensure_usages
from ..ledger import Ledger
from ..ue58 import check_style
from . import matplus
from .base import EAL, MEL, AT, capability, cvar_int, mark_graph, load_or_create, import_files, save, safe_name, ensure_writable, get_input_sig, set_input_sig
from .matgraph import Graph, compile_and_check

FEATURE_KEYS = {"toon": {"sphere", "normal_map", "world_normal_sphere", "raytracing_simplify", "material_rim", "spec_map",
                         "strand_map", "anisotropy", "detail"},
                "slab": {"sphere", "normal_map", "spec_map", "fuzz", "metal_lerp", "back_normal_keep", "sss",
                         "raytracing_simplify", "material_rim", "second_lobe", "coat", "glint", "thin_film", "detail"},
                "unlit": {"sphere"}}
DEFAULT_TEX = {"color": "T_MMDKit_White", "sphere": "T_MMDKit_Black", "normal": "T_MMDKit_FlatNormal", "mask": "T_MMDKit_WhiteMask"}


def mpc_path(cfg):
    name = cfg.get("lighting.key_direction_mpc.asset", None, "style") or f"MPC_{cfg.get('ue.asset_prefix', 'MMD')}_Head"
    return f"{cfg.require('ue.material_dir')}/{name}"


def make_plan(cfg, report):
    p = cfg.project
    inv, _ = build_inventory(p["paths"]["pmx"], p["paths"].get("texture_search", []), geometry=True, alpha=False, report=report)
    plan, _ = resolve_all(inv, cfg, report)
    for k, m in plan["masters"].items():
        allowed = FEATURE_KEYS[m["master"]]
        extra = [f for f, v in m["features"].items() if v and f not in allowed]
        if extra:
            report.warn(f"母材质 {m['name']}（{m['master']}）不支持的 features：{extra}（忽略）")
    return inv, plan


def summarize(plan, report):
    for m in plan["masters"].values():
        report.info(f"母材质 {m['name']}：{m['master']}，features={ {k: v for k, v in m['features'].items() if v} }，"
                    f"{'半透明，' if m['translucent'] else ''}材质 {m['members']}")
    for s in plan["materials"]:
        report.info(f"  #{s['index']:02d} {s['name'][:24]:24s} → {s['model']:12s} {s['master_asset']:24s} {s['blend']:11s}"
                    f"{' 双面' if s['two_sided'] else ''}{' +描边' if s['outline'].get('enabled') else ''}")


# ───────────────────────── 贴图 ─────────────────────────
def _tex_asset_name(path, model_dir):
    try:
        rel = os.path.relpath(path, model_dir)
    except ValueError:
        rel = os.path.basename(path)
    if rel.startswith(".."):
        rel = os.path.basename(path)
    return "T_" + safe_name(os.path.splitext(rel)[0]).lower()


def import_textures(cfg, plan, report):
    kit = cfg.require("paths.kit_dir"); os.makedirs(kit, exist_ok=True)
    dflt = {DEFAULT_TEX["color"]: (255, 255, 255, 255), DEFAULT_TEX["sphere"]: (0, 0, 0, 255),
            DEFAULT_TEX["normal"]: (128, 128, 255, 255), DEFAULT_TEX["mask"]: (255, 255, 255, 255)}
    jobs, kinds = [], {}
    for name, col in dflt.items():
        f = os.path.join(kit, name + ".png")
        if not os.path.isfile(f):
            write_png(f, 4, 4, col)
        jobs.append((name, f))
    kinds.update({v: k for k, v in DEFAULT_TEX.items()})
    model_dir = cfg.get("paths.model_dir") or os.path.dirname(cfg.get("paths.pmx"))
    slot_kind = {"base": "color", "sphere": "sphere", "normal": "normal", "spec": "mask", "strand": "mask"}
    for s in plan["materials"]:
        s["tex_assets"] = {}
        for slot, path in s["textures"].items():
            if not path:
                continue
            n = _tex_asset_name(path, model_dir)
            if n in kinds and kinds[n] != slot_kind[slot]:
                report.warn(f"贴图 {n} 同时被当作 {kinds[n]} 和 {slot_kind[slot]} 使用，按先出现的设置")
            if n not in kinds:
                jobs.append((n, path)); kinds[n] = slot_kind[slot]
            s["tex_assets"][slot] = n
    TCS = unreal.TextureCompressionSettings
    flip = bool(cfg.get("ue.flip_normal_green", False))
    # 输入指纹 = 源文件内容 + 决定导入设置的因素（用途 kind、法线绿通道翻转）；读回校验压缩设置和 sRGB 仍是期望值
    sigs = {n: fingerprint([p_], dict(kind=kinds[n], flip=flip, v=1)) for n, p_ in jobs}
    want = {"normal": (TCS.TC_NORMALMAP, False), "mask": (TCS.TC_MASKS, False), "sphere": (TCS.TC_DEFAULT, True),
            "color": (TCS.TC_DEFAULT, True)}
    names_of = {n: kinds[n] for n, _ in jobs}

    def verify(n, t):
        try:
            cs, srgb = want[names_of[n]]
            return t.get_editor_property("compression_settings") == cs and bool(t.get_editor_property("srgb")) == srgb
        except Exception:
            return False
    skipped = {}
    tex = import_files(jobs, cfg.require("ue.texture_dir"), report, sigs, verify, skipped)
    for n, t in tex.items():
        if t is None or n in skipped:
            continue
        k = kinds[n]
        if k == "normal":
            t.set_editor_property("compression_settings", TCS.TC_NORMALMAP); t.set_editor_property("srgb", False)
            t.set_editor_property("flip_green_channel", bool(cfg.get("ue.flip_normal_green", False)))
        elif k == "mask":
            t.set_editor_property("compression_settings", TCS.TC_MASKS); t.set_editor_property("srgb", False)
        else:
            t.set_editor_property("compression_settings", TCS.TC_DEFAULT); t.set_editor_property("srgb", True)
        if k == "sphere":
            t.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
            t.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
        save(t)
    return tex


# ───────────────────────── Toon 渐变 / Profile / SSS / MPC ─────────────────────────
def _path_of(asset):
    try:
        return asset.get_path_name() if asset is not None else None
    except Exception:
        return None


def _editor_value_matches(got, wanted, eps=1e-6):
    """Compare the simple scalar/color values used by profile settings."""
    if isinstance(wanted, (list, tuple)):
        attrs = ("r", "g", "b", "a")[:len(wanted)]
        try:
            return all(abs(float(getattr(got, key)) - float(value)) <= eps for key, value in zip(attrs, wanted))
        except (AttributeError, TypeError, ValueError):
            return False
    if isinstance(wanted, bool):
        return bool(got) == wanted
    if isinstance(wanted, (int, float)):
        try:
            return abs(float(got) - float(wanted)) <= eps
        except (TypeError, ValueError):
            return False
    return got == wanted


def import_ramp(cfg, name, defn, report):
    kit = cfg.require("paths.kit_dir")
    asset = "CL_" + safe_name(name)
    f = os.path.join(kit, asset + ".csv")
    pts = build_points(defn)
    csv_text = to_csv(pts)
    dest = cfg.require("ue.material_dir") + "/Curves"
    sig = text_fingerprint(csv_text, dict(v=1, interp="linear"))
    if EAL.does_asset_exist(f"{dest}/{asset}"):
        old = unreal.load_asset(f"{dest}/{asset}")
        if isinstance(old, unreal.CurveLinearColor) and should_skip(get_input_sig(old), sig, True):
            report.info(f"渐变 {asset}：输入未变，跳过导入")
            return old
    open(f, "w", encoding="utf-8").write(csv_text)
    t = unreal.AssetImportTask()
    for k, v in (("filename", f), ("destination_path", dest), ("destination_name", asset),
                 ("automated", True), ("replace_existing", True), ("save", True)):
        t.set_editor_property(k, v)
    fac = unreal.CSVImportFactory(); st = unreal.CSVImportSettings()
    st.set_editor_property("import_type", unreal.CSVImportType.ECSV_CURVE_LINEAR_COLOR)
    st.set_editor_property("import_curve_interp_mode", unreal.RichCurveInterpMode.RCIM_LINEAR)
    fac.set_editor_property("automated_import_settings", st); t.set_editor_property("factory", fac)
    report.action(f"导入渐变曲线 {dest}/{asset}（{len(pts)} 点）")
    AT.import_asset_tasks([t])
    c = unreal.load_asset(f"{dest}/{asset}")
    if not isinstance(c, unreal.CurveLinearColor):
        report.error(f"渐变 {asset} 导入失败（得到 {type(c).__name__}）")
        return None
    set_input_sig(c, sig, report); save(c)
    v0, v1 = c.get_linear_color_value(0.0), c.get_linear_color_value(1.0)
    report.info(f"渐变 {asset}：x=0 ({v0.r:.2f},{v0.g:.2f},{v0.b:.2f})  x=1 ({v1.r:.2f},{v1.g:.2f},{v1.b:.2f})")
    return c


def make_toon_profile(cfg, master, curves, report):
    path = f"{cfg.require('ue.material_dir')}/TP_{master['name'][2:]}"
    existed = EAL.does_asset_exist(path)
    tp = load_or_create(path, unreal.ToonProfile, unreal.ToonProfileFactory(), report)
    if tp is None:
        return None
    t = master["toon"]
    s = tp.get_editor_property("settings")
    changed = False
    for field, rn in (("diffuse_ramp", t.get("diffuse_ramp")), ("specular_ramp", t.get("specular_ramp"))):
        if rn and curves.get(rn):
            r = s.get_editor_property(field)
            if _path_of(r.get_editor_property("external_curve")) != _path_of(curves[rn]):
                r.set_editor_property("external_curve", curves[rn]); s.set_editor_property(field, r); changed = True
    for k, key in (("diffuse_ramp_include_shadow", "include_shadow"), ("diffuse_indirect_scale", "indirect_scale"),
                   ("specular_indirect_scale", "specular_indirect_scale")):
        if key in t:
            try:
                if not _editor_value_matches(s.get_editor_property(k), t[key]):
                    s.set_editor_property(k, t[key]); changed = True
            except Exception as e:
                report.error(f"{path}: {k} 设置失败（{e}）")
    if changed or not existed:
        tp.set_editor_property("settings", s); report.action(f"保存 Toon Profile {path}"); save(tp)
    else:
        report.info(f"{tp.get_name()}：设置未变，跳过保存")
    return tp


def make_sss_profile(cfg, model_def, report):
    sp = model_def.get("sss_profile", {})
    name = sp.get("name") or f"SP_{cfg.get('ue.asset_prefix', 'MMD')}_Skin"
    path = f"{cfg.require('ue.material_dir')}/{name}"
    existed = EAL.does_asset_exist(path)
    prof = load_or_create(path, unreal.SubsurfaceProfile, unreal.SubsurfaceProfileFactory(), report)
    changed = False
    if prof and sp.get("settings") not in (None, "engine_default"):
        st = prof.get_editor_property("settings")
        for k, v in sp["settings"].items():
            val = unreal.LinearColor(*v) if isinstance(v, list) else v
            try:
                if not _editor_value_matches(st.get_editor_property(k), v):
                    st.set_editor_property(k, val); changed = True
            except Exception as e: report.error(f"{name}.{k} 设置失败：{e}")
        if changed:
            prof.set_editor_property("settings", st)
    if prof and (changed or not existed):
        report.action(f"保存 SSS Profile {path}"); save(prof)
    elif prof:
        report.info(f"{name}：设置未变，跳过保存")
    return prof


def make_mpc(cfg, report):
    path = mpc_path(cfg)
    existed = EAL.does_asset_exist(path)
    mpc = load_or_create(path, unreal.MaterialParameterCollection, unreal.MaterialParameterCollectionFactoryNew(), report)
    params = list(mpc.get_editor_property("vector_parameters"))
    by_name = {str(v.get_editor_property("parameter_name")): v for v in params}
    changed = False
    for nm, val in (("HeadCenter", (0, 0, 140, 0)), ("HeadFront", (1, 0, 0, 0)), ("KeyDir", (0, 0, 1, 0))):
        if nm not in by_name:
            v = unreal.CollectionVectorParameter(); v.set_editor_property("parameter_name", nm)
            v.set_editor_property("default_value", unreal.LinearColor(*val)); params.append(v); changed = True
        elif not _editor_value_matches(by_name[nm].get_editor_property("default_value"), val):
            by_name[nm].set_editor_property("default_value", unreal.LinearColor(*val)); changed = True
    if changed or not existed:
        mpc.set_editor_property("vector_parameters", params); report.action(f"保存材质参数集 {path}"); save(mpc)
    else:
        report.info(f"{mpc.get_name()}：参数未变，跳过保存")
    return mpc


# ───────────────────────── 母材质 ─────────────────────────
def _new_material(path, report):
    m = load_or_create(path, unreal.Material, unreal.MaterialFactoryNew(), report)
    MEL.delete_all_material_expressions(m)
    m.set_editor_property("used_with_skeletal_mesh", True)
    m.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    m.set_editor_property("two_sided", False)
    m.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    m.set_editor_property("tangent_space_normal", True)
    return m


def _rt_switch(g, normal_expr, rt_expr, col=11):
    sw = g.n(unreal.MaterialExpressionRayTracingQualitySwitch, col)
    pins = list(MEL.get_material_expression_input_names(sw))
    rt_pin = next((x for x in pins if "ray" in x.lower()), pins[-1])
    g.c(normal_expr, "", sw, next(x for x in pins if x != rt_pin)); g.c(rt_expr, "", sw, rt_pin)
    return sw


def _common_color(g, f, mpc, toon):
    """贴图色 × BaseTint；Sphere（UV = 视空间法线 xy）乘/加；AmbientAdd；SelfLit；发丝；材质边缘光。返回 (颜色, 自发光, 贴图)"""
    vn = g.n(unreal.MaterialExpressionVertexNormalWS, 0)
    tr = g.n(unreal.MaterialExpressionTransform, 1, transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_WORLD,
             transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_VIEW)
    g.c(vn, "", tr, "")
    base = g.tex("BaseTex", "color")
    col = g.op(unreal.MaterialExpressionMultiply, base, "RGB", g.vector("BaseTint", (1, 1, 1, 1)), "", 5)
    emis = g.op(unreal.MaterialExpressionMultiply, g.vector("AmbientAdd", (0, 0, 0, 1)), "", g.const(1.0, 5), "", 6)
    if f.get("sphere"):
        rg = g.n(unreal.MaterialExpressionComponentMask, 2, r=True, g=True, b=False, a=False); g.c(tr, "", rg, "")
        mul = g.op(unreal.MaterialExpressionMultiply, rg, "", g.n(unreal.MaterialExpressionConstant2Vector, 2, r=0.5, g=-0.5), "", 3)
        uv = g.op(unreal.MaterialExpressionAdd, mul, "", g.n(unreal.MaterialExpressionConstant2Vector, 3, r=0.5, g=0.5), "", 4)
        sph = g.tex("SphereTex", "sphere", uv)
        smul = g.lerp(g.const(1.0, 5), "", sph, "RGB", g.scalar("SphereMul", 0.0), "", 6)
        col = g.op(unreal.MaterialExpressionMultiply, col, "", smul, "", 7)
        sadd = g.op(unreal.MaterialExpressionMultiply, sph, "RGB", g.scalar("SphereAdd", 0.0), "", 6)
        if f.get("strand_map"):
            stx = g.tex("StrandTex", "mask")
            st2 = g.op(unreal.MaterialExpressionMultiply, stx, "R", g.const(2.0, 5), "", 5)
            sts = g.n(unreal.MaterialExpressionSaturate, 6); g.c(st2, "", sts, "")
            sadd = g.op(unreal.MaterialExpressionMultiply, sadd, "", g.lerp(g.const(1.0, 6), "", sts, "", g.scalar("StrandMix", 0.0), "", 7), "", 8)
        emis = g.op(unreal.MaterialExpressionAdd, emis, "", sadd, "", 8)
    if toon:
        emis = g.op(unreal.MaterialExpressionAdd, emis, "", g.op(unreal.MaterialExpressionMultiply, col, "", g.scalar("SelfLit", 0.0), "", 8), "", 9)
    if f.get("material_rim") and mpc:
        cv = g.n(unreal.MaterialExpressionCameraVectorWS, 0)
        sv = g.n(unreal.MaterialExpressionSaturate, 3); g.c(g.op(unreal.MaterialExpressionDotProduct, vn, "", cv, "", 2), "", sv, "")
        fr = g.n(unreal.MaterialExpressionOneMinus, 4); g.c(sv, "", fr, "")
        pw = g.n(unreal.MaterialExpressionPower, 5); g.c(fr, "", pw, "Base"); g.c(g.scalar("RimSharpness", 3.0, "Rim"), "", pw, "Exp")
        kd = g.n(unreal.MaterialExpressionCollectionParameter, 1, collection=mpc, parameter_name="KeyDir")
        kdm = g.n(unreal.MaterialExpressionComponentMask, 2, r=True, g=True, b=True, a=False); g.c(kd, "", kdm, "")
        bk = g.n(unreal.MaterialExpressionOneMinus, 4); g.c(g.op(unreal.MaterialExpressionDotProduct, vn, "", kdm, "", 3), "", bk, "")
        bks = g.n(unreal.MaterialExpressionSaturate, 5); g.c(bk, "", bks, "")
        rim = g.op(unreal.MaterialExpressionMultiply, pw, "", bks, "", 6)
        thr = g.scalar("RimThreshold", 0.25, "Rim")
        ss = g.n(unreal.MaterialExpressionSmoothStep, 7); g.c(thr, "", ss, "Min")
        g.c(g.op(unreal.MaterialExpressionAdd, thr, "", g.scalar("RimSoft", 0.05, "Rim"), "", 6), "", ss, "Max"); g.c(rim, "", ss, "Value")
        vx = g.n(unreal.MaterialExpressionComponentMask, 2, r=True, g=False, b=False, a=False); g.c(tr, "", vx, "")
        sds = g.n(unreal.MaterialExpressionSaturate, 5)
        g.c(g.op(unreal.MaterialExpressionAdd, g.op(unreal.MaterialExpressionMultiply, vx, "", g.const(8.0, 3), "", 3), "", g.const(0.5, 4), "", 4), "", sds, "")
        rc = g.lerp(g.vector("RimColorL", (0.3, 0.9, 1.0, 1), "Rim"), "", g.vector("RimColorR", (0.7, 0.5, 1.0, 1), "Rim"), "", sds, "", 6)
        re2 = g.op(unreal.MaterialExpressionMultiply, g.op(unreal.MaterialExpressionMultiply, ss, "", rc, "", 8), "", g.scalar("RimStrength", 0.0, "Rim"), "", 9)
        emis = g.op(unreal.MaterialExpressionAdd, emis, "", re2, "", 10)
    if f.get("raytracing_simplify"):     # 光追命中（Lumen 反射/GI）里视线相关的项会算错 → 走简化版（自发光 0）
        emis = _rt_switch(g, emis, g.n(unreal.MaterialExpressionConstant3Vector, 10, constant=unreal.LinearColor(0, 0, 0, 1)))
    return col, emis, base, vn


def _normal(g, strength_default):
    nt = g.tex("NormalTex", "normal")
    flat = g.n(unreal.MaterialExpressionConstant3Vector, 5, constant=unreal.LinearColor(0, 0, 1, 1))
    return g.lerp(flat, "", nt, "RGB", g.scalar("NormalStrength", strength_default), "", 7)


def _spec_intensity(g):
    st = g.tex("SpecTex", "mask")
    lum = g.op(unreal.MaterialExpressionDotProduct, st, "RGB", g.n(unreal.MaterialExpressionConstant3Vector, 5, constant=unreal.LinearColor(0.667, 0.667, 0.667, 1)), "", 6)
    sat = g.n(unreal.MaterialExpressionSaturate, 7); g.c(lum, "", sat, "")
    return sat, st


def _keep_back_normal(g, nrm):
    """双面材质：法线始终朝向镜头。BackNormalKeep：1 = 朝向镜头，0 = UE 默认"""
    vn = g.n(unreal.MaterialExpressionVertexNormalWS, 6); cv = g.n(unreal.MaterialExpressionCameraVectorWS, 6)
    cu = g.n(unreal.MaterialExpressionCustom, 7)
    cu.set_editor_property("code", "return dot(N * TS, V) < 0.0 ? -1.0 : 1.0;")
    cu.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT1)
    ins = []
    for nm in ("N", "V", "TS"):
        ci = unreal.CustomInput(); ci.set_editor_property("input_name", nm); ins.append(ci)
    cu.set_editor_property("inputs", ins)
    g.c(vn, "", cu, "N"); g.c(cv, "", cu, "V"); g.c(g.n(unreal.MaterialExpressionTwoSidedSign, 6), "", cu, "TS")
    sgn = g.lerp(g.const(1.0, 7), "", cu, "", g.scalar("BackNormalKeep", 1.0), "", 7)
    v = g.op(unreal.MaterialExpressionAppendVector, g.n(unreal.MaterialExpressionConstant2Vector, 7, r=1.0, g=1.0), "", sgn, "", 8)
    return g.op(unreal.MaterialExpressionMultiply, nrm, "", v, "", 8)


def build_toon_master(path, master, toon_profile, mpc, deftex, report):
    f = master["features"]; m = _new_material(path, report); g = Graph(m, report, deftex)
    col, emis, base, _ = _common_color(g, f, mpc, True)
    bsdf = g.n(unreal.MaterialExpressionSubstrateToonBSDF, 11)
    bsdf.set_editor_property("toon_profile", toon_profile)
    pin, _ = g.pins(bsdf, "Toon BSDF")
    pin("basecolor", col); pin("emissivecolor", emis); pin("roughness", g.scalar("Roughness", 0.5)); pin("metallic", g.const(0.0, 10))
    if f.get("spec_map"):
        inten, _ = _spec_intensity(g)
        pin("specular", g.op(unreal.MaterialExpressionMultiply, inten, "", g.scalar("Specular", 0.5), "", 9))
    else:
        pin("specular", g.scalar("Specular", 0.3))
    if f.get("anisotropy"):
        pin("anisotropy", g.scalar("Anisotropy", 0.0))
    if f.get("world_normal_sphere"):      # 世界空间法线 + 向「头部中心」球面法线混合（FaceSphere 参数）
        m.set_editor_property("tangent_space_normal", False)
        nt = _normal(g, 0.0)
        tw = g.n(unreal.MaterialExpressionTransform, 8, transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_TANGENT,
                 transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
        g.c(nt, "", tw, "")
        hc = g.n(unreal.MaterialExpressionComponentMask, 7, r=True, g=True, b=True, a=False)
        g.c(g.n(unreal.MaterialExpressionCollectionParameter, 6, collection=mpc, parameter_name="HeadCenter"), "", hc, "")
        ns = g.n(unreal.MaterialExpressionNormalize, 9)
        g.c(g.op(unreal.MaterialExpressionSubtract, g.n(unreal.MaterialExpressionWorldPosition, 7), "", hc, "", 8), "", ns, "")
        out = g.n(unreal.MaterialExpressionNormalize, 10); g.c(g.lerp(tw, "", ns, "", g.scalar("FaceSphere", 0.0), "", 10), "", out, "")
        pin("normal", _rt_switch(g, out, tw) if f.get("raytracing_simplify") else out)
    elif f.get("normal_map"):
        pin("normal", _normal(g, 0.5))
    g.p(bsdf, "", unreal.MaterialProperty.MP_FRONT_MATERIAL)
    g.p(base, "A", unreal.MaterialProperty.MP_OPACITY_MASK)
    return m


def build_slab_master(path, master, sss_profile, mpc, deftex, report):
    f = master["features"]; m = _new_material(path, report); g = Graph(m, report, deftex)
    if master["translucent"]:
        m.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    col, emis, base, _ = _common_color(g, f, mpc, False)
    slab = g.n(unreal.MaterialExpressionSubstrateSlabBSDF, 11)
    pin, _ = g.pins(slab, "Slab BSDF")
    if f.get("spec_map"):
        inten, st = _spec_intensity(g)
        rough = g.lerp(g.scalar("RoughMax", 0.9), "", g.scalar("RoughMin", 0.45), "", st, "A", 8)
        spec = g.op(unreal.MaterialExpressionMultiply, inten, "", g.scalar("Specular", 0.35), "", 9)
    else:
        rough = g.scalar("Roughness", 0.5)
        spec = g.scalar("Specular", 0.35)
    f0 = g.op(unreal.MaterialExpressionMultiply, spec, "", g.const(0.08, 9), "", 10)      # Specular 0.5 = F0 0.04
    diff = col
    if f.get("metal_lerp"):
        metal = g.scalar("Metallic", 0.0)
        f0 = g.lerp(f0, "", col, "", metal, "", 10)
        om = g.n(unreal.MaterialExpressionOneMinus, 9); g.c(metal, "", om, "")
        diff = g.op(unreal.MaterialExpressionMultiply, col, "", om, "", 10)
    pin("diffusealbedo", diff); pin("f0", f0); pin("roughness", rough); pin("emissivecolor", emis)
    if f.get("sss"):
        slab.set_editor_property("sub_surface_type", unreal.MaterialSubSurfaceType.MSS_DIFFUSION)
        if sss_profile:
            slab.set_editor_property("subsurface_profile", sss_profile); m.set_editor_property("subsurface_profile", sss_profile)
        pin("sssmfpscale", g.scalar("SSSAmount", 1.0))
    if f.get("normal_map"):
        n = _normal(g, 1.0)
        pin("normal", _keep_back_normal(g, n) if f.get("back_normal_keep") else n)
    if f.get("fuzz"):
        pin("fuzzamount", g.scalar("FuzzAmount", 0.0))
        pin("fuzzcolor", g.op(unreal.MaterialExpressionMultiply, col, "", g.vector("FuzzTint", (1.3, 1.3, 1.3, 1)), "", 10))
        pin("fuzzroughness", g.scalar("FuzzRoughness", 0.6))
    out = slab
    if master["translucent"]:
        w = g.n(unreal.MaterialExpressionSubstrateWeight, 12)
        wp = list(MEL.get_material_expression_input_names(w))
        wkey = next((x for x in wp if "weight" in x.lower()), wp[-1])
        g.c(slab, "", w, next(x for x in wp if x != wkey))
        s = g.n(unreal.MaterialExpressionSaturate, 9)
        g.c(g.op(unreal.MaterialExpressionAdd, base, "A", g.scalar("OpacityAdd", 0.0), "", 8), "", s, "")
        g.c(s, "", w, wkey); out = w
    else:
        g.p(base, "A", unreal.MaterialProperty.MP_OPACITY_MASK)
    g.p(out, "", unreal.MaterialProperty.MP_FRONT_MATERIAL)
    return m


def build_unlit_master(path, master, mpc, deftex, report):
    f = master["features"]; m = _new_material(path, report); g = Graph(m, report, deftex)
    m.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    if master["translucent"]:
        m.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    col, emis, base, _ = _common_color(g, f, mpc, False)
    g.p(g.op(unreal.MaterialExpressionAdd, col, "", emis, "", 10), "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    g.p(base, "A", unreal.MaterialProperty.MP_OPACITY if master["translucent"] else unreal.MaterialProperty.MP_OPACITY_MASK)
    return m


def build_outline_master(path, deftex, report):
    """背面外扩描边（覆盖材质）；宽度随相机距离 clamp(d/300, 0.3, 4) 变化；颜色 = 贴图×Darken 与固定色按 ColorMix 混合"""
    m = _new_material(path, report); g = Graph(m, report, deftex)
    m.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    m.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    m.set_editor_property("two_sided", True)
    base = g.tex("BaseTex", "color")
    tc = g.op(unreal.MaterialExpressionMultiply, base, "RGB", g.scalar("OutlineDarken", 0.25), "", 3)
    c = g.lerp(tc, "", g.vector("OutlineColor", (0, 0, 0, 1)), "", g.scalar("OutlineColorMix", 0.0), "", 4)
    g.p(c, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    om = g.n(unreal.MaterialExpressionOneMinus, 4); g.c(g.n(unreal.MaterialExpressionTwoSidedSign, 3), "", om, "")
    g.p(om, "", unreal.MaterialProperty.MP_OPACITY_MASK)
    wp = g.n(unreal.MaterialExpressionWorldPosition, 5)
    try: wp.set_editor_property("world_position_shader_offset", unreal.WorldPositionIncludedOffsets.WPT_EXCLUDE_ALL_SHADER_OFFSETS)
    except Exception: pass
    dist = g.op(unreal.MaterialExpressionDistance, g.n(unreal.MaterialExpressionCameraPositionWS, 5), "", wp, "", 6)
    cl = g.n(unreal.MaterialExpressionClamp, 8, min_default=0.3, max_default=4.0)
    g.c(g.op(unreal.MaterialExpressionMultiply, dist, "", g.const(1 / 300.0, 6), "", 7), "", cl, "")
    w = g.op(unreal.MaterialExpressionMultiply, cl, "", g.scalar("OutlineWidth", 0.1), "", 9)
    g.p(g.op(unreal.MaterialExpressionMultiply, g.n(unreal.MaterialExpressionVertexNormalWS, 9), "", w, "", 10), "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)
    return m


# Only graph-building code belongs in a graph signature.  File-level hashing
# made import/cache/reporting changes rebuild every master material.
_GRAPH_COMMON = [Graph, _new_material, _rt_switch, _common_color]
_GRAPH_BUILDERS = {
    "toon": [build_toon_master],
    "slab": [build_slab_master],
    "unlit": [build_unlit_master],
    "outline": [build_outline_master],
    # UE 5.8 扩展：旧构图 + 附加节点。单独的种类，不影响上面几种的签名
    "toon_plus": [build_toon_master, matplus.decorate_toon],
    "slab_plus": [build_slab_master, matplus.decorate_slab],
}
_LEGACY_GRAPH_CODE = [
    [("materials.py", "1d837e74272e1c2ffec10ee108daffd7d8e9c058"), ("matgraph.py", "b658269c52049e34d1e0469ca01e6994aabbe7b2")],
    [("materials.py", "6835f1e6dc58ae689e36341c16fa86dc519574ab"), ("matgraph.py", "3cc3425b555d9cf8ca0616d2ff089616f0e0e6eb")],
]
_LEGACY_COMPAT_CODE = {
    "toon": "d26291ec6c8729213cc0ba255d97a77de68c3242",
    "slab": "19f4e5852be9129fadbb101fde068d97d037e900",
    "unlit": "5bb88702de58d5d0f1ae0073cfb86f4ceb5060fa",
    "outline": "d912d5b79a65e70b10ebfbf469220d2aef55a226",
}


def _material_graph_signatures(signature_kind, builder_kind, payload):
    objects = _GRAPH_COMMON + _GRAPH_BUILDERS[builder_kind]
    current = graph_signature_objects(signature_kind, payload, objects)
    # A legacy file signature is safe only while the current graph builders are
    # byte-for-byte the reviewed migration target.  Any future builder edit
    # disables legacy reuse automatically and forces a real rebuild.
    compat = graph_signature_objects("compat", {}, objects)
    legacy = ({graph_signature_digests(signature_kind, payload, code) for code in _LEGACY_GRAPH_CODE}
              if compat == _LEGACY_COMPAT_CODE.get(builder_kind) else set())
    return current, legacy


def _existing_graph(path, signature_kind, builder_kind, payload, report):
    """Reuse a scoped graph or an exact, code-guarded phase-2 file signature."""
    current, legacy = _material_graph_signatures(signature_kind, builder_kind, payload)
    if not EAL.does_asset_exist(path):
        return None, current
    asset = unreal.load_asset(path)
    try:
        stored = EAL.get_metadata_tag(asset, GRAPH_TAG)
    except Exception:
        stored = None
    if stored == current:
        return asset, current
    if stored in legacy:
        # Keep the old parent tag so instance fingerprints remain valid; a
        # metadata-only migration would otherwise rewrite every instance.
        report.info(f"{asset.get_name()}：旧文件签名与当前构图一致，复用（保留标签以避免实例重写）")
        return asset, current
    return None, current


# ───────────────────────── 实例 ─────────────────────────
def _param_names(master):
    out = {}
    for kind, fn in (("scalar", "get_scalar_parameter_names"), ("vector", "get_vector_parameter_names"), ("texture", "get_texture_parameter_names")):
        try:
            out[kind] = {str(x) for x in getattr(MEL, fn)(master)}
        except Exception:
            out[kind] = None
    return out


def _set_param(mi, k, v, names, report):
    try:
        if isinstance(v, unreal.Texture):
            if names["texture"] is not None and k not in names["texture"]:
                report.warn(f"{mi.get_name()}: 母材质没有贴图参数 {k}（这个结构用不到）"); return
            MEL.set_material_instance_texture_parameter_value(mi, k, v)
            got = MEL.get_material_instance_texture_parameter_value(mi, k)
            ok = got is not None and got.get_path_name() == v.get_path_name()
        elif isinstance(v, (list, tuple)):
            if names["vector"] is not None and k not in names["vector"]:
                report.warn(f"{mi.get_name()}: 母材质没有颜色参数 {k}（这个结构用不到）"); return
            c = list(v) + [1.0] * (4 - len(v))
            MEL.set_material_instance_vector_parameter_value(mi, k, unreal.LinearColor(*c[:4]))
            got = MEL.get_material_instance_vector_parameter_value(mi, k)
            ok = abs(got.r - c[0]) + abs(got.g - c[1]) + abs(got.b - c[2]) < 1e-3
        else:
            if names["scalar"] is not None and k not in names["scalar"]:
                report.warn(f"{mi.get_name()}: 母材质没有数值参数 {k}（这个结构用不到）"); return
            MEL.set_material_instance_scalar_parameter_value(mi, k, float(v))
            ok = abs(MEL.get_material_instance_scalar_parameter_value(mi, k) - float(v)) < 1e-4
    except Exception as e:
        ok = False; report.warn(f"{mi.get_name()}: 参数 {k} 设置异常 {e}")
    if not ok:
        report.error(f"{mi.get_name()}: 参数 {k} 读回不一致")


def _instance(path, parent, report):
    mi = load_or_create(path, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew(), report)
    MEL.set_material_instance_parent(mi, parent)
    return mi


def _overrides(mi, blend, two_sided):
    o = mi.get_editor_property("base_property_overrides")
    o.set_editor_property("override_blend_mode", blend == "masked")
    if blend == "masked":
        o.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    o.set_editor_property("override_two_sided", True)
    o.set_editor_property("two_sided", bool(two_sided))
    mi.set_editor_property("base_property_overrides", o)


from ..naming import norm_slot as _norm_slot, map_slots as _map_slots     # noqa: E402  与离线 FBX 检查共用同一份规则


def slot_mapping(cfg, plan, report):
    """只读：网格体槽 → 方案材质序号。返回 (mesh, slots, mapping)；失败返回 None（已记错误）"""
    mesh = unreal.load_asset(cfg.require("ue.skeletal_mesh"))
    if not isinstance(mesh, unreal.SkeletalMesh):
        report.error(f"找不到骨骼网格体 {cfg.get('ue.skeletal_mesh')}"); return None
    slots = list(mesh.get_editor_property("materials"))
    names = [str(s.get_editor_property("material_slot_name")) for s in slots]
    mapping = _map_slots(names, [(s["name"], s["index"]) for s in plan["materials"]])
    if len(mapping) < len(slots):
        if cfg.get("ue.slot_order_fallback") and len(slots) == len(plan["materials"]):
            report.warn(f"槽名只对上 {len(mapping)}/{len(slots)}，按 ue.slot_order_fallback = true 用顺序补齐（请目视核对）")
            for i in range(len(slots)): mapping.setdefault(i, i)
        else:
            miss = [names[i] for i in range(len(slots)) if i not in mapping]
            report.error_many("材质槽对不上 PMX 材质名", miss, "确认无误时可设 ue.slot_order_fallback = true")
            return None
    report.info(f"网格体 {mesh.get_name()}：{len(slots)} 个槽全部对上方案材质")
    return mesh, slots, mapping


def assign_slots(cfg, plan, mi, mio, report, sm=None):
    sm = sm or slot_mapping(cfg, plan, report)
    if sm is None:
        return
    mesh, slots, mapping = sm
    pth = lambda o: o.get_path_name() if o is not None else None
    changed = 0
    for i, s in enumerate(slots):
        p = mapping[i]
        if pth(s.get_editor_property("material_interface")) != pth(mi[p]) or pth(s.get_editor_property("overlay_material_interface")) != pth(mio.get(p)):
            s.set_editor_property("material_interface", mi[p])
            s.set_editor_property("overlay_material_interface", mio.get(p))
            changed += 1
    if changed:
        report.action(f"给网格体 {mesh.get_name()} 的 {changed} 个槽改挂材质")
        mesh.set_editor_property("materials", slots)
    sub = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)
    overlay_changed = False
    for i in mapping:
        want = mio.get(mapping[i])
        try:
            got = sub.get_material_slot_overlay_material(mesh, i)
            if (got.get_path_name() if got else None) != (want.get_path_name() if want else None):
                sub.set_material_slot_overlay_material(mesh, i, want); overlay_changed = True
        except Exception as e:
            report.warn(f"描边核对失败：{e}"); break
    if changed or overlay_changed:
        save(mesh)
    else:
        report.info(f"网格体 {mesh.get_name()}：槽位和描边与目标一致，没有写入")
    report.info(f"网格体 {mesh.get_name()}：{len(mapping)} 个槽已挂上材质，描边 {sum(1 for i in mapping if mapping[i] in mio)} 个")


def _morph_names(mesh, report):
    """骨骼网格体的 Morph Target 名字（SkeletalMesh.get_all_morph_target_names）；读不到按「没有」处理并警告"""
    if mesh is None:
        return []
    try:
        return list(mesh.get_all_morph_target_names() or [])
    except Exception as e:
        report.warn(f"读不到 Morph Target 列表（{type(e).__name__}: {e}）：按没有 Morph 处理，材质不开启 MorphTargets 用途")
        return []


def run(cfg, report, dry_run):
    inv, plan = make_plan(cfg, report)
    summarize(plan, report)
    # 计划阶段（Dry Run 也执行）：Substrate 节点类、网格体与槽位映射
    need = {"toon": "MaterialExpressionSubstrateToonBSDF", "slab": "MaterialExpressionSubstrateSlabBSDF"}
    for m in plan["masters"].values():
        if m["master"] in need:
            capability(report, need[m["master"]], f"{m['name']} 需要 Substrate")
    need58 = check_style(cfg.style)[1]
    if need58 and cvar_int("r.Substrate.ProjectGBufferFormat") != 1:
        report.error_many("这些功能需要 Substrate 的 Adaptive GBuffer（工程现在是 Blendable，会被引擎忽略或简化）", need58,
                          "项目设置 → 渲染 → Substrate GBuffer Format = Adaptive（要重启并重编着色器），或关掉这些 features")
    sm = slot_mapping(cfg, plan, report)
    report.raise_if_errors("材质方案")
    report.plan(f"创建/重建母材质 {len(plan['masters'])} 个：{[m['name'] for m in plan['masters'].values()]}")
    report.plan(f"创建/更新材质实例 {len(plan['materials'])} 个、渐变 {len(plan['ramps'])} 条，并挂到网格体 {len(sm[1])} 个槽")
    if dry_run:
        return plan
    ensure_writable(cfg, report)
    with Ledger(report, "材质"):
        tex = import_textures(cfg, plan, report)
        deftex = {k: tex[v] for k, v in DEFAULT_TEX.items()}
        curves = {rn: import_ramp(cfg, rn, d, report) for rn, d in plan["ramps"].items()}
        need_mpc = any(m["features"].get("material_rim") or m["features"].get("world_normal_sphere") for m in plan["masters"].values())
        mpc = make_mpc(cfg, report) if need_mpc else None
        mdir = cfg.require("ue.material_dir")
        masters = {}
        compiled = {}
        morphs = _morph_names(sm[0] if sm else None, report)
        usages = needed_usages(morphs)
        if morphs:
            report.info(f"网格体有 {len(morphs)} 个 Morph Target：母材质开启用途 {usages}（实例继承）")
        pth = lambda o: o.get_path_name() if o is not None else None
        for m in plan["masters"].values():
            path = f"{mdir}/{m['name']}"
            tp = sp = None
            if m["master"] == "toon":
                tp = make_toon_profile(cfg, m, curves, report)
                matplus.extend_toon_profile(cfg, m, tp, report)
            elif m["master"] == "slab" and m["features"].get("sss"):
                mdef = next((cfg.style["models"][n] for n in m["models"] if cfg.style["models"][n].get("sss_profile")), {})
                sp = make_sss_profile(cfg, mdef, report)
            # 构图签名：母材质结构 + 引用的资产；成员列表不影响图结构，不算在内
            payload = dict(master={k: v for k, v in m.items() if k not in ("members", "models")}, toon_profile=pth(tp),
                           sss_profile=pth(sp), mpc=pth(mpc), deftex={k: pth(v) for k, v in deftex.items()}, usages=usages)
            plus = matplus.is_plus(m["master"], m["features"], m["toon"])
            mat, sig = _existing_graph(path, "master", m["master"] + ("_plus" if plus else ""), payload, report)
            if mat is not None:
                report.info(f"{m['name']}：构图签名未变，跳过重建")
                ensure_usages(MEL, unreal.MaterialUsage, usages, mat, report)     # 签名命中时也读回确认，缺了就补
                compiled[m["name"]] = True
            else:
                if m["master"] == "toon":
                    mat = build_toon_master(path, m, tp, mpc, deftex, report)
                    if plus: matplus.decorate_toon(mat, m, report, matplus.detail_texture(cfg, m, report))
                elif m["master"] == "slab":
                    mat = build_slab_master(path, m, sp, mpc, deftex, report)
                    if plus: matplus.decorate_slab(mat, m, report, matplus.detail_texture(cfg, m, report))
                else:
                    mat = build_unlit_master(path, m, mpc, deftex, report)
                ensure_usages(MEL, unreal.MaterialUsage, usages, mat, report)      # 最终 recompile 之前设置
                compiled[m["name"]] = compile_and_check(mat, report)
                if compiled[m["name"]]:                # 只有明确返回空错误列表才写签名
                    mark_graph(mat, sig, report)
            masters[m["name"]] = mat
        outline = None
        if any(s["outline"].get("enabled") for s in plan["materials"]):
            opath = f"{mdir}/M_{cfg.get('ue.asset_prefix', 'MMD')}_Outline"
            outline_payload = dict(deftex={k: pth(v) for k, v in deftex.items()}, usages=usages)
            outline, sig = _existing_graph(opath, "outline", "outline", outline_payload, report)
            if outline is not None:
                report.info(f"{outline.get_name()}：构图签名未变，跳过重建")
                ensure_usages(MEL, unreal.MaterialUsage, usages, outline, report)
                compiled[outline.get_name()] = True
            else:
                outline = build_outline_master(opath, deftex, report)
                ensure_usages(MEL, unreal.MaterialUsage, usages, outline, report)
                compiled[outline.get_name()] = compile_and_check(outline, report)
                if compiled[outline.get_name()]:     # 只有明确返回空错误列表才写签名
                    mark_graph(outline, sig, report)
        gate_slot_assignment(compiled, report)     # 编译失败/无法确认的母材质：不建实例、不挂槽
        report.raise_if_errors("材质（母材质编译）")
        idir = cfg.require("ue.instance_dir")
        mi, mio = {}, {}
        n_skip = 0

        def inst_sig(parent, payload):
            from ..graphsig import TAG as GTAG
            try:
                psig = EAL.get_metadata_tag(parent, GTAG)
            except Exception:
                psig = None
            return fingerprint([], dict(parent=parent.get_path_name(), parent_sig=psig, payload=payload, v=1))

        def inst_current(inst, parent, sig):
            """实例已存在、父材质没变、输入指纹一致 → 无需再写参数/保存"""
            try:
                par = inst.get_editor_property("parent")
                return should_skip(get_input_sig(inst), sig, True, par is not None and par.get_path_name() == parent.get_path_name())
            except Exception:
                return False
        for s in plan["materials"]:
            parent = masters[s["master_asset"]]
            ipath = f"{idir}/MI_{s['index']:02d}_{safe_name(s['name'])}"
            tex_paths = {slot: (tex[n].get_path_name() if tex.get(n) else None) for slot, n in s.get("tex_assets", {}).items()}
            sig = inst_sig(parent, dict(params=s["params"], tex=tex_paths, blend=s["blend"], two_sided=s["two_sided"]))
            existing_i = unreal.load_asset(ipath) if EAL.does_asset_exist(ipath) else None
            if existing_i is not None and inst_current(existing_i, parent, sig):
                inst = existing_i; n_skip += 1
            else:
                n_err = len(report.errors)
                inst = _instance(ipath, parent, report)
                names = _param_names(parent)
                for k, v in s["params"].items():
                    _set_param(inst, k, v, names, report)
                for slot, param in (("base", "BaseTex"), ("sphere", "SphereTex"), ("normal", "NormalTex"), ("spec", "SpecTex"), ("strand", "StrandTex")):
                    n = s.get("tex_assets", {}).get(slot)
                    if n and tex.get(n):
                        _set_param(inst, param, tex[n], names, report)
                _overrides(inst, s["blend"], s["two_sided"])
                MEL.update_material_instance(inst)
                if len(report.errors) == n_err:
                    set_input_sig(inst, sig, report)
                save(inst)
            mi[s["index"]] = inst
            o = s["outline"]
            if o.get("enabled") and outline:
                opath = f"{idir}/MIO_{s['index']:02d}_{safe_name(s['name'])}"
                base_n = s.get("tex_assets", {}).get("base")
                osig = inst_sig(outline, dict(base=tex[base_n].get_path_name() if base_n else None, width=o.get("width", 0.1), darken=o.get("darken", 0.25),
                                              color=o.get("color", [0, 0, 0, 1]), src=o.get("color_source", "texture")))
                existing_o = unreal.load_asset(opath) if EAL.does_asset_exist(opath) else None
                if existing_o is not None and inst_current(existing_o, outline, osig):
                    oi = existing_o; n_skip += 1
                else:
                    n_err = len(report.errors)
                    oi = _instance(opath, outline, report)
                    on = _param_names(outline)
                    if base_n:
                        _set_param(oi, "BaseTex", tex[base_n], on, report)
                    _set_param(oi, "OutlineWidth", o.get("width", 0.1), on, report)
                    _set_param(oi, "OutlineDarken", o.get("darken", 0.25), on, report)
                    _set_param(oi, "OutlineColor", o.get("color", [0, 0, 0, 1]), on, report)
                    _set_param(oi, "OutlineColorMix", 0.0 if o.get("color_source", "texture") == "texture" else 1.0, on, report)
                    MEL.update_material_instance(oi)
                    if len(report.errors) == n_err:
                        set_input_sig(oi, osig, report)
                    save(oi)
                mio[s["index"]] = oi
        if n_skip:
            report.info(f"材质实例：{n_skip} 个输入与父材质均未变，跳过参数写入和保存")
        report.raise_if_errors("材质（执行，挂槽之前）")       # 挂槽是最后一步：之前失败时网格体不会引用到即将被回滚删除的实例
        assign_slots(cfg, plan, mi, mio, report, sm)
        report.raise_if_errors("材质（执行）")
    return plan
