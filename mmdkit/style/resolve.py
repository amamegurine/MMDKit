# mmdkit/style/resolve.py — 材质清单 + Style Profile + 项目覆盖 → 每个材质的「材质方案」（纯数据，可离线生成和审阅）
#
# 决定顺序（后面的覆盖前面的，每一步都记进 trace，方便查「这个值是谁设的」）：
#   1. classify.rules：按顺序找第一条命中的规则 → 材质模型（model）+ 标签；
#      规则写 continue = true 时只加标签、继续往下匹配；都没命中 → classify.fallback
#   2. 模型默认值：master / features / params / toon / blend / two_sided / outline
#   3. PMX 原始数据按 [shading] 的开关参与：Sphere 模式、Diffuse/Ambient 颜色、Edge、双面标记、Toon 贴图
#   4. Style 的 material_overrides（风格层面的局部覆盖）
#   5. 项目的 material_overrides（这个模型/这首歌特有的修正，优先级最高）
# match 条件（全部满足才算命中）：
#   index（数字或列表）、name / name_en（完全相同，可列表）、name_regex、texture（文件名，不区分大小写，可列表）、
#   texture_regex、sphere_regex、sphere_mode、toon（文件名）、flag（PMX 绘制标记名，可列表）、
#   tag（已有标签之一）、model（当前模型名）、memo_regex
import copy
import json
import os
import re

from ..config.loader import deep_merge
from ..report import Report
from ..ue58 import toon_extras

MATCH_KEYS = {"index", "name", "name_en", "name_regex", "texture", "texture_regex", "sphere_regex", "sphere_mode",
              "toon", "flag", "tag", "model", "memo_regex", "any"}


def _as_list(v):
    return v if isinstance(v, list) else [v]


def _base(p):
    return os.path.basename((p or "").replace("\\", "/")).lower()


def matches(cond, mat, state):
    """cond: match 字典；mat: 清单里的材质；state: 当前已决定的 {model, tags}"""
    unknown = set(cond) - MATCH_KEYS
    if unknown:
        raise ValueError(f"match 里有不认识的条件 {sorted(unknown)}（可用：{sorted(MATCH_KEYS)}）")
    for k, v in cond.items():
        if k == "any":
            if not any(matches(c, mat, state) for c in v): return False
        elif k == "index":
            if mat["index"] not in _as_list(v): return False
        elif k in ("name", "name_en"):
            if mat.get(k) not in _as_list(v): return False
        elif k == "name_regex":
            if not re.search(v, mat["name"]) and not re.search(v, mat.get("name_en") or ""): return False
        elif k == "texture":
            if _base(mat.get("texture")) not in [x.lower() for x in _as_list(v)]: return False
        elif k == "texture_regex":
            if not re.search(v, mat.get("texture") or "", re.I): return False
        elif k == "sphere_regex":
            if not re.search(v, mat.get("sphere") or "", re.I): return False
        elif k == "sphere_mode":
            if mat.get("sphere_mode") not in _as_list(v): return False
        elif k == "toon":
            if _base(mat.get("toon")) not in [x.lower() for x in _as_list(v)]: return False
        elif k == "flag":
            if not all(f in mat.get("flag_names", []) for f in _as_list(v)): return False
        elif k == "tag":
            if not set(_as_list(v)) & set(state.get("tags", [])): return False
        elif k == "model":
            if state.get("model") not in _as_list(v): return False
        elif k == "memo_regex":
            if not re.search(v, mat.get("memo") or ""): return False
    return True


def _model_defaults(style, model_name):
    m = style["models"][model_name]
    return dict(model=model_name, group=m.get("group", model_name), master=m["master"], features=copy.deepcopy(m.get("features", {})),
                params=copy.deepcopy(m.get("params", {})), toon=copy.deepcopy(m.get("toon", {})),
                blend=m.get("blend", "pmx_auto"), two_sided=m.get("two_sided", "pmx"),
                outline=copy.deepcopy(m.get("outline", {})), textures={})


def resolve_material(mat, style, project, model_dir, report):
    trace, tags, model = [], [], None
    for i, rule in enumerate(style.get("classify", {}).get("rules", [])):
        if matches(rule["match"], mat, dict(model=model, tags=tags)):
            tags += [t for t in _as_list(rule.get("tags", [])) if t not in tags]
            if "model" in rule and model is None:
                model = rule["model"]; trace.append(f"classify.rules[{i}] → model {model}")
            if not rule.get("continue", False) and model is not None:
                break
    if model is None:
        model = style.get("classify", {}).get("fallback")
        if not model:
            report.error(f"#{mat['index']} {mat['name']}: 没有分类规则命中，也没有 classify.fallback")
            return None
        trace.append(f"classify.fallback → model {model}")
    spec = _model_defaults(style, model)
    spec["tags"] = tags
    sh = style.get("shading", {})
    # ---- PMX 数据按开关参与 ----
    if sh.get("use_pmx_diffuse"):
        spec["params"].setdefault("BaseTint", list(mat["diffuse"][:3]) + [1.0]); trace.append("BaseTint ← PMX diffuse")
    amb = float(sh.get("use_pmx_ambient", 0.0) or 0.0)
    if amb > 0:
        spec["params"].setdefault("AmbientAdd", [c * amb for c in mat["ambient"]] + [1.0]); trace.append(f"AmbientAdd ← PMX ambient × {amb}")
    if sh.get("use_pmx_specular"):
        spec["params"].setdefault("SpecularTint", list(mat["specular"]) + [1.0])
        spec["params"].setdefault("SpecularPower", mat["specular_power"]); trace.append("SpecularTint/Power ← PMX specular")
    spec["pmx_two_sided"] = mat["no_cull"]
    spec["pmx"] = {k: mat[k] for k in ("diffuse", "ambient", "specular", "specular_power", "edge", "edge_size",
                                         "edge_color", "toon", "sphere", "sphere_mode", "flag_names")}
    _apply_override_list(spec, mat, style.get("material_overrides", []), "style.material_overrides", trace, style)
    _apply_override_list(spec, mat, project.get("material_overrides", []), "project.material_overrides", trace, style)
    _finalize(spec, mat, style, model_dir, report, trace)
    spec.update(index=mat["index"], name=mat["name"], trace=trace)
    return spec


def _apply_override_list(spec, mat, overrides, label, trace, style):
    for i, ov in enumerate(overrides):
        if not matches(ov["match"], mat, dict(model=spec["model"], tags=spec["tags"])):
            continue
        s = ov.get("set", {})
        if "model" in s and s["model"] != spec["model"]:
            keep = dict(tags=spec["tags"], pmx_two_sided=spec.get("pmx_two_sided"), pmx=spec.get("pmx"),
                        textures=spec.get("textures", {}), params_from_pmx={k: spec["params"][k] for k in
                        ("BaseTint", "AmbientAdd", "SpecularTint", "SpecularPower") if k in spec["params"]})
            spec.clear(); spec.update(_model_defaults(style, s["model"]))
            pf = keep.pop("params_from_pmx"); spec.update(keep)
            for k, v in pf.items(): spec["params"].setdefault(k, v)
            trace.append(f"{label}[{i}] → model {s['model']}（模型默认值重新套用，之前的覆盖作废）")
        for k, v in s.items():
            if k == "model":
                continue
            if k == "tags":
                spec["tags"] += [t for t in _as_list(v) if t not in spec["tags"]]
            elif isinstance(v, dict) and isinstance(spec.get(k), dict):
                spec[k] = deep_merge(spec[k], v)
            else:
                spec[k] = copy.deepcopy(v)
            trace.append(f"{label}[{i}] → {k} = {v}")



def _finalize(spec, mat, style, model_dir, report, trace):
    sh = style.get("shading", {})
    f = spec["features"]
    paths = mat.get("paths", {})
    # 贴图：基础色 / Sphere 来自 PMX；法线等额外贴图来自覆盖（相对模型文件夹）
    tex = {"base": paths.get("texture"), "sphere": None}
    sm = mat["sphere_mode"]
    sphere_on = sh.get("sphere", "pmx") == "pmx" and f.get("sphere", True) and paths.get("sphere") and sm in ("add", "multiply")
    if sphere_on:
        tex["sphere"] = paths["sphere"]
        if sm == "multiply":
            spec["params"]["SphereMul"], spec["params"]["SphereAdd"] = 1.0, 0.0
        else:
            spec["params"].setdefault("SphereAdd", float(sh.get("sphere_strength", 1.0)))
            spec["params"]["SphereMul"] = 0.0
    else:
        spec["params"]["SphereAdd"] = 0.0; spec["params"]["SphereMul"] = 0.0
    spec["sphere_mode"] = sm if sphere_on else "off"
    for k, rel in spec.get("textures", {}).items():
        if not rel:
            continue
        p = rel if os.path.isabs(rel) else os.path.join(model_dir, rel)
        if not os.path.isfile(p):
            report.warn(f"#{mat['index']} {mat['name']}: 覆盖指定的 {k} 贴图不存在：{p}"); p = None
        tex[k] = p
    spec["textures"] = tex
    # 双面
    ts = spec["two_sided"]
    spec["two_sided"] = mat["no_cull"] if ts == "pmx" else bool(ts)
    g = mat.get("geometry", {})
    if spec["two_sided"] and g.get("pairs") and not spec.get("allow_coincident_two_sided"):
        report.error(f"#{mat['index']} {mat['name']}: 设成双面，但有 {g['pairs']} 对重合反向面（必然 z-fighting）。"
                     f"改单面，或在覆盖里写 allow_coincident_two_sided = true 明确接受")
    # 混合模式
    if spec["blend"] == "pmx_auto":
        a = mat.get("alpha", {})
        if mat["diffuse"][3] < 0.999:
            spec["blend"] = "translucent"; trace.append("blend ← PMX diffuse alpha < 1")
        elif a.get("semi", 0) > 0.05:
            spec["blend"] = "translucent"; trace.append(f"blend ← 贴图半透明像素 {a['semi']:.0%}")
        elif a.get("transparent", 0) > 0.01:
            spec["blend"] = "masked"; trace.append(f"blend ← 贴图透明像素 {a['transparent']:.0%}")
        else:
            spec["blend"] = "opaque"
    # 描边
    mode = sh.get("edge", "profile")
    o = spec["outline"]
    if mode == "off":
        spec["outline"] = dict(enabled=False)
    elif mode == "pmx":
        en = mat["edge"] and mat["edge_size"] > 0
        spec["outline"] = dict(enabled=bool(o["enabled"]) if "enabled" in o else en,
                               width=mat["edge_size"] * float(sh.get("edge_cm_per_unit", 0.1)),
                               color=list(mat["edge_color"]), color_source="pmx", darken=o.get("darken", 1.0))
    else:
        spec["outline"] = dict(enabled=bool(o.get("enabled", False)), width=float(o.get("width", 0.1)),
                               color=o.get("color", [0, 0, 0, 1]), color_source=o.get("color_source", "texture"),
                               darken=float(o.get("darken", 0.25)))
    # Toon 渐变：名字 "pmx" → 用这个材质自己的 Toon 贴图
    tn = spec["toon"]
    if spec["master"] == "toon":
        for rk in ("diffuse_ramp", "specular_ramp"):
            if tn.get(rk) == "pmx":
                tp = paths.get("toon")
                if tp:
                    tn[rk] = "pmx:" + _base(tp); tn.setdefault("ramp_files", {})[tn[rk]] = tp
                else:
                    fb = tn.get("pmx_fallback")
                    if not fb:
                        report.error(f"#{mat['index']} {mat['name']}: {rk} = pmx，但 Toon 贴图 {mat['toon']} 找不到，且没设 toon.pmx_fallback")
                    tn[rk] = fb
                    trace.append(f"toon.{rk}: PMX Toon {mat['toon']} 不可用 → {fb}")


def master_key(spec):
    """决定材质实例挂在哪个母材质上：母材质结构由 group（模型的 group，默认=模型名）+ master + features
    + Toon 渐变 + 是否半透明决定。features 里的数值（例如 face_sphere_normal=0.6）是实例参数，不影响母材质结构"""
    feats = ",".join(f"{k}={spec['features'][k]}" for k in sorted(spec["features"]) if not isinstance(spec["features"][k], (int, float)) or isinstance(spec["features"][k], bool))
    toon = ""
    if spec["master"] == "toon":
        t = spec["toon"]
        toon = f"|{t.get('diffuse_ramp')}|{t.get('specular_ramp')}|{t.get('include_shadow')}|{t.get('indirect_scale')}|{t.get('specular_indirect_scale')}"
        x = toon_extras(t)                      # UE 5.8 扩展：没写就不进键，旧风格的分组不变
        if x: toon += "|" + json.dumps(x, sort_keys=True, ensure_ascii=False)
    return f"{spec['group']}|{spec['master']}|{feats}|{'T' if spec['blend'] == 'translucent' else 'O'}{toon}"


def resolve_all(inventory, cfg, report=None):
    """返回 plan = dict(materials=[spec...], masters={key: dict(name, master, features, toon, members)}, ramps={name: def})"""
    r = report or Report("材质方案")
    style, project = cfg.style, cfg.project
    model_dir = project.get("paths", {}).get("model_dir") or os.path.dirname(inventory["pmx"])
    specs = []
    for mat in inventory["materials"]:
        s = resolve_material(mat, style, project, model_dir, r)
        if s: specs.append(s)
    prefix = project.get("ue", {}).get("asset_prefix", "MMD")
    masters, used = {}, {}
    for s in specs:
        k = master_key(s)
        if k not in masters:
            base = f"M_{prefix}_{s['group']}" + ("_Translucent" if s["blend"] == "translucent" else "")
            n = used.get(base, 0); used[base] = n + 1
            masters[k] = dict(name=base if n == 0 else f"{base}_V{n + 1}", master=s["master"], group=s["group"],
                              features=s["features"], toon=s["toon"], translucent=s["blend"] == "translucent", members=[], models=[])
        masters[k]["members"].append(s["index"]); s["master_asset"] = masters[k]["name"]
        if s["model"] not in masters[k]["models"]:
            masters[k]["models"].append(s["model"])
    ramps = {}
    for m in masters.values():
        for rk in ("diffuse_ramp", "specular_ramp"):
            rn = m["toon"].get(rk)
            if not rn: continue
            if rn.startswith("pmx:"):
                ramps[rn] = dict(deep_merge(style.get("pmx_toon_ramp", {"type": "texture"}), {"type": "texture", "file": m["toon"]["ramp_files"][rn]}))
            elif rn in style.get("ramps", {}):
                ramps[rn] = style["ramps"][rn]
            else:
                r.error(f"母材质 {m['name']} 用到未定义的渐变 {rn}")
    return dict(style=style.get("meta", {}).get("profiles"), materials=specs, masters=masters, ramps=ramps), r
