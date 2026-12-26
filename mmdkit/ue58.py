# mmdkit/ue58.py — UE 5.8 扩展功能的名字、默认值和检查（纯 Python，离线可测）
# 全部默认关闭；风格里没写这些键时，母材质结构、构图签名和以前完全一样。
from . import patterns
from .shotkeys import check_shots, check_pulse

# [models.X.features]（master = "slab"）→ 实例参数 = 默认值
SLAB = {
    "second_lobe": dict(HazeRoughness=0.55, HazeWeight=0.35),                    # 第二层高光：丝绸、皮革的柔光晕
    "coat": dict(CoatAmount=1.0, CoatRoughness=0.06, CoatF0=0.04),               # 上面再盖一层清漆：漆皮、车漆
    "glint": dict(GlintDensity=0.35, GlintScale=60.0),                           # 细闪；密度 0 = 极稀，1 = 没有闪
    "detail": dict(DetailScale=40.0, DetailNormal=0.6, DetailRough=0.25),         # 织纹 / 皮革颗粒："weave" 或 "leather"，乘在模型 UV 上
    "thin_film": dict(FilmThickness=0.045, FilmIOR=1.5),                         # 薄膜彩光；厚度 1 = 10 微米
}
NEEDS_ADAPTIVE = ("second_lobe", "coat", "glint")                                # Blendable GBuffer 会忽略 / 简化掉
# [models.X.toon] 里的扩展键
TOON = ("hatch", "edge_noise", "shadow_extinction", "pattern_uv")
PATTERN_UV = ("screen", "mesh")
LIGHT_SHOT = ("color", "intensity")
GRADE_ZONES = ("shadows", "midtones", "highlights")
GRADE_OPS = ("saturation", "contrast", "gamma", "gain", "offset")
LENS = {"flare_intensity": "lens_flare_intensity", "flare_threshold": "lens_flare_threshold", "flare_bokeh_size": "lens_flare_bokeh_size",
        "flare_tint": "lens_flare_tint", "vignette": "vignette_intensity", "vignette_color": "vignette_color", "vignette_size": "vignette_size",
        "vignette_softness": "vignette_softness", "grain": "film_grain_intensity", "grain_scale": "film_grain_scale", "sharpen": "sharpen"}
LOCAL_EXPOSURE = {"highlight": "local_exposure_highlight_contrast_scale", "shadow": "local_exposure_shadow_contrast_scale", "detail": "local_exposure_detail_strength"}


def _num(v): return isinstance(v, (int, float)) and not isinstance(v, bool)


def slab_features(features): return [k for k in SLAB if features.get(k)]
def is_plus(master, features, toon):
    """这个母材质要不要接扩展节点；False = 和以前完全一样"""
    return bool(toon_extras(toon) or features.get("detail")) if master == "toon" else bool(slab_features(features)) if master == "slab" else False
def toon_extras(toon): return {k: toon[k] for k in TOON if k in toon}


def film_grade_value(v, op):
    """数字 → [1,1,1,数字]（offset 是 [0,0,0,数字]）；[r,g,b] → 整体倍数 1（offset 0）；[r,g,b,a] 原样"""
    base = 0.0 if op == "offset" else 1.0
    if _num(v): return [base, base, base, float(v)]
    v = [float(x) for x in v]
    return v + [base] if len(v) == 3 else v


def _check_grade(g, where):
    out = []
    ok = lambda v: _num(v) or (isinstance(v, list) and len(v) in (3, 4) and all(_num(x) for x in v))
    for k, v in g.items():
        if k in GRADE_OPS:
            if not ok(v): out.append(f"{where}.{k} 必须是数字、[r,g,b] 或 [r,g,b,a]")
        elif k in GRADE_ZONES:
            if not isinstance(v, dict): out.append(f"{where}.{k} 必须是表"); continue
            for kk, vv in v.items():
                if kk not in GRADE_OPS: out.append(f"{where}.{k}.{kk} 不认识（可用 {GRADE_OPS}）")
                elif not ok(vv): out.append(f"{where}.{k}.{kk} 必须是数字、[r,g,b] 或 [r,g,b,a]")
        elif k not in ("shots", "start", "blend", "lut", "lut_intensity"): out.append(f"{where}.{k} 不认识")
    return out


def check_style(style):
    """返回 (错误, 需要 Adaptive GBuffer 的功能说明列表)"""
    err, need = [], []
    for name, m in (style.get("models") or {}).items():
        f = m.get("features") or {}
        on = slab_features(f)
        if m.get("master") == "toon": on = [k for k in on if k != "detail"]           # 织纹 / 皮革颗粒两种材质都能用
        if on and m.get("master") != "slab": err.append(f"models.{name}：{on} 只能用在 master = 'slab' 的模型上")
        if on and m.get("blend") == "translucent": err.append(f"models.{name}：{on} 不支持半透明材质")
        if f.get("detail") and f["detail"] not in patterns.DETAIL: err.append(f"models.{name}.features.detail 可选 {patterns.DETAIL}")
        need += [f"models.{name}.{k}" for k in on if k in NEEDS_ADAPTIVE]
        t = m.get("toon") or {}
        if toon_extras(t) and m.get("master") != "toon": err.append(f"models.{name}：{sorted(toon_extras(t))} 只能用在 master = 'toon' 的模型上")
        h = t.get("hatch")
        if h is not None:
            if not isinstance(h, dict) or h.get("pattern", "lines") not in patterns.HATCH: err.append(f"models.{name}.toon.hatch.pattern 可选 {patterns.HATCH}")
            elif not _num(h.get("strength", 1.0)) or not 0 <= h.get("strength", 1.0) <= 1: err.append(f"models.{name}.toon.hatch.strength 必须在 0～1")
            elif not _num(h.get("size", 12)) or not 1 <= h.get("size", 12) <= 100: err.append(f"models.{name}.toon.hatch.size 必须在 1～100")
        e = t.get("edge_noise")
        if e is not None and (not isinstance(e, dict) or not _num(e.get("strength", 0.06)) or not _num(e.get("size", 6)) or e.get("size", 6) < 1):
            err.append(f"models.{name}.toon.edge_noise 需要数字 strength 和 ≥ 1 的 size")
        if "shadow_extinction" in t and (not _num(t["shadow_extinction"]) or not 0 <= t["shadow_extinction"] <= 100): err.append(f"models.{name}.toon.shadow_extinction 必须在 0～100")
        if t.get("pattern_uv", "screen") not in PATTERN_UV: err.append(f"models.{name}.toon.pattern_uv 可选 {PATTERN_UV}")
    for L in (style.get("lighting") or {}).get("lights") or []:
        w = f"灯 {L.get('label')}"
        if "shots" in L: err += check_shots(L["shots"], LIGHT_SHOT, w + ".shots")
        err += check_pulse(L.get("pulse"), w + ".pulse")
        lf = L.get("light_function")
        if lf is not None:
            if not isinstance(lf, dict) or lf.get("pattern") not in patterns.GOBO: err.append(f"{w}.light_function.pattern 可选 {patterns.GOBO}")
            if L.get("type", "directional") == "rect": err.append(f"{w}：矩形光源不支持 light_function（引擎限制）")
        if L.get("units", "candela") not in ("candela", "lumen", "unitless"): err.append(f"{w}.units 可选 candela / lumen / unitless")
        if "size" in L and (L.get("type") != "rect" or not isinstance(L["size"], list) or len(L["size"]) != 2): err.append(f"{w}.size = [宽, 高]，只用于 type = 'rect'")
        if L.get("megalights_shadow", "default") not in ("default", "raytracing", "vsm"): err.append(f"{w}.megalights_shadow 可选 default / raytracing / vsm")
    P = style.get("post") or {}
    R = P.get("rim") or {}
    if "shots" in R: err += check_shots(R["shots"], ("left", "right", "strength"), "post.rim.shots")
    err += check_pulse(R.get("pulse"), "post.rim.pulse")
    G = P.get("grade") or {}
    err += _check_grade(G, "post.grade")
    if "shots" in G:
        err += check_shots(G["shots"], GRADE_OPS + GRADE_ZONES, "post.grade.shots")
        for i, s in enumerate(G["shots"] if isinstance(G["shots"], list) else []):
            if isinstance(s, dict): err += _check_grade(s, f"post.grade.shots[{i}]")
    for sec, table in (("lens", LENS), ("local_exposure", LOCAL_EXPOSURE)):
        bad = sorted(set(P.get(sec) or {}) - set(table))
        if bad: err.append(f"post.{sec} 有不认识的键 {bad}（可用 {sorted(table)}）")
    return err, need
