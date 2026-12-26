# mmdkit/shotkeys.py — 「按镜头变化」和「跟拍子变亮」的关键帧计算（纯 Python，离线可测）
#   shots = [{ start = 帧, blend = 过渡帧数(默认 0 = 硬切), <属性> = 值 }, …]；没写的属性沿用默认值
#   pulse = { start = 第一拍的帧, period = 每拍帧数(可以是小数), amount = 增加的比例, decay = 衰减帧数, every = 每几拍一次, from = 起, to = 止 }
# 输出 [(帧, 值, "hold"|"linear")]，帧严格递增；值是数字或数字元组。
import math


def check_shots(shots, allowed, where):
    """返回错误文字列表"""
    out = []
    if not isinstance(shots, list): return [f"{where} 必须是列表"]
    prev = None
    for i, s in enumerate(shots):
        if not isinstance(s, dict) or isinstance(s.get("start"), bool) or not isinstance(s.get("start"), int):
            out.append(f"{where}[{i}] 需要整数 start（起始帧）"); continue
        if prev is not None and s["start"] <= prev: out.append(f"{where}[{i}].start = {s['start']} 没有递增")
        prev = s["start"]
        b = s.get("blend", 0)
        if isinstance(b, bool) or not isinstance(b, int) or b < 0: out.append(f"{where}[{i}].blend = {b!r} 必须是 ≥ 0 的整数帧")
        bad = sorted(set(s) - set(allowed) - {"start", "blend"})
        if bad: out.append(f"{where}[{i}] 有不认识的键 {bad}（可用 {sorted(allowed)}）")
    return out


def check_pulse(p, where):
    if p is None: return []
    if not isinstance(p, dict): return [f"{where} 必须是表"]
    out = []
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if not num(p.get("period")) or p["period"] < 2: out.append(f"{where}.period 必须 ≥ 2 帧")
    if not num(p.get("amount", 0.5)) or p.get("amount", 0.5) < 0: out.append(f"{where}.amount 必须 ≥ 0")
    if not num(p.get("decay", 6)) or p.get("decay", 6) < 1: out.append(f"{where}.decay 必须 ≥ 1 帧")
    return out


def _tup(v): return tuple(float(x) for x in v) if isinstance(v, (list, tuple)) else float(v)


def steps(shots, prop, default, fr):
    """每段一个值；blend > 0 时在换段后的 blend 帧里线性过渡"""
    cur = _tup(default); before = [s for s in shots if s["start"] <= fr[0]]
    for s in before:
        cur = _tup(s[prop]) if prop in s else _tup(default)
    keys = [(fr[0], cur, "hold")]
    for s in shots:
        if s["start"] <= fr[0] or s["start"] >= fr[1]: continue
        v = _tup(s[prop]) if prop in s else _tup(default)
        if v == cur: continue
        b = int(s.get("blend", 0))
        if b:
            while keys and keys[-1][0] >= s["start"]: keys.pop()
            keys += [(s["start"], cur, "linear"), (min(s["start"] + b, fr[1] - 1), v, "hold")]
        else:
            while keys and keys[-1][0] >= s["start"]: keys.pop()
            keys.append((s["start"], v, "hold"))
        cur = v
    return keys


def value_at(keys, f):
    last = keys[0]
    for i, k in enumerate(keys):
        if k[0] > f: break
        last = k
        if k[2] == "linear" and i + 1 < len(keys) and keys[i + 1][0] > f:
            a, b, t = k[1], keys[i + 1][1], (f - k[0]) / float(keys[i + 1][0] - k[0])
            return tuple(x + (y - x) * t for x, y in zip(a, b)) if isinstance(a, tuple) else a + (b - a) * t
    return last[1]


def with_pulse(keys, pulse, fr):
    """在数值关键帧上叠加拍子：拍点那一帧变成 (1 + amount) 倍，decay 帧内线性回落"""
    if not pulse: return keys
    P, d, amt = float(pulse["period"]), int(pulse.get("decay", 6)), float(pulse.get("amount", 0.5))
    f0, f1 = max(fr[0], int(pulse.get("from", fr[0]))), min(fr[1], int(pulse.get("to", fr[1])))
    every = max(1, int(pulse.get("every", 1))); d = min(d, int(P * every) - 1)
    hits = []; i = 0
    while True:
        f = int(math.floor(float(pulse.get("start", 0)) + i * P * every + 0.5)); i += 1
        if f >= f1: break
        if f >= f0: hits.append(f)
    out = {k[0]: (k[1], k[2]) for k in keys}
    marks = sorted(k[0] for k in keys)
    for h in hits:
        end = min([h + d, fr[1] - 1] + [m for m in marks if h < m <= h + d])     # 回落途中换段：到换段为止
        for f in (k for k in list(out) if h < k < end): out.pop(f)
        if h - 1 >= fr[0] and h - 1 not in out: out[h - 1] = (value_at(keys, h - 1), "hold")
        out[h] = (value_at(keys, h) * (1 + amt), "linear")
        if end > h and end not in marks: out[end] = (value_at(keys, end), "hold")
    return [(f,) + out[f] for f in sorted(out)]
