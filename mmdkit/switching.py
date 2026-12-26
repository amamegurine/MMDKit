# mmdkit/switching.py — 按镜头换人、换场景：哪些 Actor 在哪几帧出现（纯 Python，离线可测）
#
#   [switch]
#   hide = ["Miku", "Miku_B"]                 # 用「隐藏」切换的 Actor（角色）：隐藏时动作和物理照常推进，切回来头发不会从静止开始
#   park = ["Set_Castle", "Set_Street"]       # 用「挪走」切换的场景根 Actor：不出场时整套降到地下（park_z）；根和子物体都要是可移动
#   park_z = -100000.0
#   shots = [ { start = 0, show = ["Miku", "Set_Castle"] }, { start = 240, show = ["Miku_B", "Set_Street"] } ]


def _int(v): return isinstance(v, int) and not isinstance(v, bool)


def check(sw, frame_range=None, cuts=None):
    """返回 (错误, 警告)"""
    if not sw: return [], []
    if not isinstance(sw, dict): return ["[switch] 必须是表"], []
    E, W = [], []; hide, park = sw.get("hide") or [], sw.get("park") or []; names = list(hide) + list(park)
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup: E.append(f"[switch] hide / park 里重复：{dup}")
    if not names: E.append("[switch] hide 和 park 都是空的")
    shots = sw.get("shots") or []
    if not shots: E.append("[switch] 没有 shots")
    prev = None; used = set()
    for i, s in enumerate(shots):
        if not isinstance(s, dict) or not _int(s.get("start")): E.append(f"switch.shots[{i}] 需要整数 start"); continue
        f = s["start"]; show = s.get("show") or []
        if prev is not None and f <= prev: E.append(f"switch.shots[{i}].start = {f} 没有递增")
        if i == 0 and frame_range and f != frame_range[0]: E.append(f"switch.shots[0].start 必须是起始帧 {frame_range[0]}")
        if frame_range and f >= frame_range[1]: E.append(f"switch.shots[{i}].start = {f} 超出 timing.frame_range")
        prev = f; bad = [n for n in show if n not in names]; used |= set(show)
        if bad: E.append(f"switch.shots[{i}].show 里的 {bad} 不在 hide / park 里")
        if not show: W.append(f"switch.shots[{i}]（第 {f} 帧起）什么都不显示")
        if cuts is not None and i and f not in cuts: W.append(f"switch.shots[{i}].start = {f} 不是镜头硬切帧，会在画面里突然换")
    idle = [n for n in names if n not in used]
    if idle and shots: W.append(f"[switch] {idle} 一次都没出场")
    return E, W


def keys(sw, name):
    """[(帧, 是否出场)]，只在变化处有键"""
    out = []
    for s in sw["shots"]:
        v = name in (s.get("show") or [])
        if not out or out[-1][1] != v: out.append((s["start"], v))
    return out
