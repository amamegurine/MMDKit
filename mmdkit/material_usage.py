# mmdkit/material_usage.py — 母材质用途（Usage）设置（不依赖 unreal，MEL / 枚举由调用方传入，可离线测试）
#   UE 5.8 MaterialEditingLibrary：set_base_material_usage(material, usage, value=True)（set_material_usage 已弃用）、
#   has_material_usage(material, usage)；枚举 MaterialUsage.MATUSAGE_SKELETAL_MESH / MATUSAGE_MORPH_TARGETS。
#   只改母材质，实例继承（不使用 5.8 新增的实例级 set_material_usage_override）。
#   必须在母材质最终 recompile 之前设置，避免材质被二次编译；用途集合进构图签名，网格体增减 Morph 时会重建。
SKELETAL = "MATUSAGE_SKELETAL_MESH"
MORPH = "MATUSAGE_MORPH_TARGETS"


def needed_usages(morph_names):
    """骨骼网格体母材质总是需要 SKELETAL_MESH；网格体有 Morph Target 才加 MORPH_TARGETS（不给所有材质开全部用途）"""
    return [SKELETAL, MORPH] if morph_names else [SKELETAL]


def ensure_usages(mel, usage_enum, names, mat, report):
    """让母材质具备 names 里的用途；返回本次新设置的用途名列表。枚举缺失、设置后读回仍为 False → 报错"""
    changed = []
    setter = getattr(mel, "set_base_material_usage", None) or getattr(mel, "set_material_usage", None)
    for n in names:
        u = getattr(usage_enum, n, None)
        if u is None:
            report.error(f"{mat.get_name()}: 当前 UE 没有 MaterialUsage.{n}"); continue
        if mel.has_material_usage(mat, u):
            continue
        if setter is None:
            report.error(f"{mat.get_name()}: MaterialEditingLibrary 没有 set_base_material_usage / set_material_usage"); continue
        try:
            setter(mat, u)
        except Exception as e:
            report.error(f"{mat.get_name()}: 设置用途 {n} 失败：{type(e).__name__}: {e}"); continue
        if mel.has_material_usage(mat, u):
            changed.append(n)
            report.info(f"{mat.get_name()}: 已开启用途 {n}")
        else:
            report.error(f"{mat.get_name()}: 设置用途 {n} 后读回仍为关闭")
    return changed


def check_usages(mel, usage_enum, names, mat, report):
    """只读核对（preflight 用）：母材质是否具备 names 里的用途；不设置任何东西。返回缺少的用途名列表"""
    missing = []
    for n in names:
        u = getattr(usage_enum, n, None)
        if u is None:
            report.error(f"{mat.get_name()}: 当前 UE 没有 MaterialUsage.{n}"); missing.append(n); continue
        try:
            ok = bool(mel.has_material_usage(mat, u))
        except Exception as e:
            report.warn(f"{mat.get_name()}: 读不到用途 {n}（{type(e).__name__}: {e}）"); continue
        if not ok:
            missing.append(n)
    if missing:
        report.error(f"{mat.get_name()}: 缺少用途 {missing}（先跑 materials）")
    else:
        report.info(f"{mat.get_name()}: 用途 {list(names)} 已开启")
    return missing
