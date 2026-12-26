# mmdkit/compile_result.py — 材质重编译结果判定（纯 Python，不依赖 unreal，可离线测试）
#   UE 5.8 的 MaterialEditingLibrary.recompile_material 返回编译错误列表：空列表 = 明确成功。
#   只有「明确返回空列表」才算成功（才允许写构图签名）；非空 = 编译错误；
#   返回 None / 非序列（5.7 及以前的行为或未知）/ 抛异常 = 无法可靠判断，一律按失败处理且不写签名。


def check_recompile(recompile, name, report):
    """调用 recompile()（无参）并判定。返回 True 仅当它明确返回空错误列表。"""
    try:
        result = recompile()
    except Exception as e:
        report.warn(f"{name}: 重编译抛出异常（{type(e).__name__}: {e}）→ 无法判断编译是否成功，不写构图签名，需要人工确认")
        return False
    if result is None or isinstance(result, (str, bytes, dict)):
        report.warn(f"{name}: recompile_material 没有返回错误列表（返回 {type(result).__name__}；UE 5.8 应返回列表）"
                    f"→ 无法可靠判断编译是否成功，不写构图签名，需要人工确认")
        return False
    try:
        errors = list(result)
    except TypeError:
        report.warn(f"{name}: recompile_material 返回了无法遍历的 {type(result).__name__} → 无法判断编译是否成功，不写构图签名")
        return False
    if errors:
        shown = "；".join(str(x) for x in errors[:5]) + (f"（共 {len(errors)} 条）" if len(errors) > 5 else "")
        report.error(f"{name}: 材质编译错误：{shown}")
        return False
    report.info(f"{name}: 编译完成（recompile_material 返回空错误列表）")
    return True


def gate_slot_assignment(compiled, report):
    """compiled: {材质名: 本次是否明确编译成功（签名命中跳过重建的算 True）}。
    只要有一个不是 True 就报错并返回 False——调用方不得把失败/无法确认的材质挂到网格体"""
    bad = sorted(n for n, ok in compiled.items() if not ok)
    if bad:
        report.error(f"母材质 {bad} 没有明确编译成功：不挂到网格体，不写构图签名（修复后重跑；已建好的资产由失败清理处理）")
        return False
    return True
