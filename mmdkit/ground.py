# mmdkit/ground.py — 接地影的地面模式（纯 Python，可离线测试；不依赖 unreal）
#   项目配置 [ground]（场景相关，所以放项目配置而不是风格）：
#     mode = "fixed_height"   z = 0.0                       固定高度（世界 Z，cm）
#     mode = "actor"          actor = { label = "SM_Floor" }  指定唯一地面 Actor（取其包围盒顶面）
#     mode = "trace"          逐采样帧从双脚中点向下射线
#     mode = "off"                                         关闭接地影（不建贴花）
#   没有默认模式：开了接地影却没写 [ground].mode → 计划阶段报错。匹配不到或匹配多个 → 报错，不猜。
MODES = ("fixed_height", "actor", "trace", "off")
SELECTOR_KEYS = ("label", "tag", "path", "mesh", "label_regex")
# UE Python exposes the built-in trace channels with their collision-channel
# names.  Do not rely on numeric/query ordinals: project collision settings can
# make that mapping ambiguous, while these names are stable in the generated
# 5.8 API.
TRACE_CHANNELS = {"visibility": "ECC_VISIBILITY", "camera": "ECC_CAMERA"}
TRACE_DEFAULTS = dict(start_above_cm=150.0, max_distance_cm=1000.0, channel="visibility", complex=True,
                      max_jump_cm=30.0, exclude_label_regex=None)


def validate_ground(g, contact_shadow_enabled=True):
    """返回 (规范化后的 dict, 错误列表)。g 是 [ground] 表（可为 None）"""
    errs = []
    if not g:
        if contact_shadow_enabled:
            errs.append("接地影已开启，但项目配置缺少 [ground].mode（fixed_height / actor / trace / off）；"
                        "不再用 actors.floor 的正则去猜地面")
        return dict(mode="off" if not contact_shadow_enabled else None), errs
    mode = g.get("mode")
    if mode not in MODES:
        return dict(mode=None), [f"ground.mode = {mode!r} 不合法（可选 {list(MODES)}）"]
    out = dict(mode=mode)
    if mode == "fixed_height":
        z = g.get("z")
        if isinstance(z, bool) or not isinstance(z, (int, float)):
            errs.append("ground.mode = fixed_height 需要数值 ground.z（世界 Z，cm）")
        else:
            out["z"] = float(z)
    elif mode == "actor":
        sel = g.get("actor")
        if isinstance(sel, str):
            sel = {"label": sel}
        if not isinstance(sel, dict) or not any(sel.get(k) for k in SELECTOR_KEYS):
            errs.append(f"ground.mode = actor 需要 ground.actor（字符串标签，或 {' / '.join(SELECTOR_KEYS)} 之一的表）")
        else:
            out["actor"] = sel
    elif mode == "trace":
        t = dict(TRACE_DEFAULTS)
        t.update({k: v for k, v in g.items() if k in TRACE_DEFAULTS})
        for k in ("start_above_cm", "max_distance_cm", "max_jump_cm"):
            if isinstance(t[k], bool) or not isinstance(t[k], (int, float)) or t[k] <= 0:
                errs.append(f"ground.{k} 必须是正数")
        if str(t["channel"]).lower() not in TRACE_CHANNELS:
            errs.append(f"ground.channel = {t['channel']!r} 不合法（可选 {sorted(TRACE_CHANNELS)}）")
        out.update(t)
    unknown = set(g) - {"mode", "z", "actor"} - set(TRACE_DEFAULTS)
    if unknown:
        errs.append(f"ground 里有不认识的键 {sorted(unknown)}")
    return out, errs


def check_unique(n_matches, selector):
    """指定地面 Actor 必须恰好匹配 1 个。返回错误文字或 None"""
    if n_matches == 1:
        return None
    if n_matches == 0:
        return f"ground.actor {selector} 在场景里没有匹配到任何 Actor（不会猜别的地面）"
    return f"ground.actor {selector} 匹配到 {n_matches} 个 Actor，必须恰好 1 个（把选择器写具体，不会自动挑一个）"


def parse_hit(res):
    """兼容 line_trace_single 在 Python 里的几种返回形态：HitResult / (bool, HitResult) / None。
    返回 (命中?, impact_point(x, y, z) 或 None, hit_actor 或 None)；无法解析按「未命中」处理，不猜"""
    if res is None:
        return False, None, None
    hit = res
    if isinstance(res, (tuple, list)):
        if not res:
            return False, None, None
        if isinstance(res[0], bool) and not res[0]:
            return False, None, None
        hit = next((x for x in res if hasattr(x, "get_editor_property")), None)
        if hit is None:
            return False, None, None
    try:
        if not hit.get_editor_property("blocking_hit"):
            return False, None, None
        p = hit.get_editor_property("impact_point")
        actor = None
        try:
            actor = hit.get_editor_property("hit_actor") if hasattr(hit, "get_editor_property") else None
        except Exception:
            pass
        return True, (p.x, p.y, p.z), actor
    except Exception:
        return False, None, None


def trace_summary(frames, results, max_jump_cm):
    """results: {frame: z 或 None（未命中）}。返回 (错误列表, 警告列表)。
    未命中 → 错误（不用别处的高度顶替）；相邻采样高度跳变超过阈值 → 警告"""
    errs, warns = [], []
    miss = [f for f in frames if results.get(f) is None]
    if miss:
        errs.append(f"地面射线在 {len(miss)} 个采样帧没有命中（例如帧 {miss[:5]}）：检查 ground.start_above_cm / "
                    f"max_distance_cm / 通道，或该处地面没有碰撞；不会用别处的高度顶替")
    prev = None
    jumps = []
    for f in frames:
        z = results.get(f)
        if z is None:
            continue
        if prev is not None and abs(z - prev[1]) > max_jump_cm:
            jumps.append((prev[0], f, z - prev[1]))
        prev = (f, z)
    if jumps:
        warns.append(f"地面高度在 {len(jumps)} 处相邻采样间跳变超过 {max_jump_cm} cm（例如帧 {jumps[0][0]}→{jumps[0][1]}：{jumps[0][2]:+.1f} cm）："
                     f"可能射线打到了桌面/道具，用 ground.exclude_label_regex 排除，或检查碰撞")
    return errs, warns
