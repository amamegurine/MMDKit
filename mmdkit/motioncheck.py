# mmdkit/motioncheck.py — 录好的头发 / 布料动作有没有毛病（纯 Python，离线可测）
#   sudden   一帧之内突然改变速度（看上去是「抽一下」）
#   crossings 发束从手臂的一侧跳到另一侧（没有绕过去 = 穿过去了）
import re


def _sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def _len(a): return _dot(a, a) ** .5
def _cross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def tracks(take, bones, start=None, end=None):
    """{骨骼序号: [位置…]}，[start, end)；返回 (帧列表, 轨迹)"""
    F = list(range(max(take.first, take.first if start is None else start), min(take.last + 1, take.last + 1 if end is None else end)))
    T = {b: [] for b in bones}
    for f in F:
        p = take.positions(f, bones)
        for b in bones: T[b].append(p[b])
    return F, T


def sudden(frames, T, cuts=(), limit_cm=12.0):
    """[(帧, 骨骼序号, 厘米)]：|x[f+1] - 2x[f] + x[f-1]| 最大的骨骼超过 limit_cm。跨镜头硬切的不算。同时返回最大值"""
    cuts, out, top = set(cuts), [], (None, None, 0.0)
    for k in range(1, len(frames) - 1):
        f = frames[k]
        if f in cuts or f + 1 in cuts: continue
        best = (0.0, None)
        for b, x in T.items():
            a, c, d = x[k - 1], x[k], x[k + 1]
            v = _len((d[0] - 2 * c[0] + a[0], d[1] - 2 * c[1] + a[1], d[2] - 2 * c[2] + a[2]))
            if v > best[0]: best = (v, b)
        if best[0] > top[2]: top = (f, best[1], best[0])
        if best[0] > limit_cm: out.append((f, best[1], best[0]))
    return out, top


def _closest(p1, q1, p2, q2):
    """两条直线最近处的参数 s、t 和带符号的距离"""
    d1, d2, r = _sub(q1, p1), _sub(q2, p2), _sub(p1, p2)
    a, e, f, c, b = _dot(d1, d1), _dot(d2, d2), _dot(d2, r), _dot(d1, r), _dot(d1, d2)
    den = a * e - b * b
    if den < 1e-9: return None
    n = _cross(d1, d2)
    return (b * f - c * e) / den, (a * f - b * c) / den, _dot(r, n) / max(_len(n), 1e-9)


def crossings(frames, T, chains, limbs, cuts=(), reach_cm=14.0):
    """chains：{名字: [骨骼序号…]}；limbs：{名字: (骨骼序号 a, b)}。返回 [(帧, 发束, 肢体)]，6 帧内的同一处合并"""
    cuts, out = set(cuts), {}
    for cn, chain in chains.items():
        for i, j in zip(chain, chain[1:]):
            for ln, (a, b) in limbs.items():
                prev = None
                for k, f in enumerate(frames):
                    q = _closest(T[i][k], T[j][k], T[a][k], T[b][k])
                    ok = q is not None and 0 < q[0] < 1 and .04 < q[1] < .96 and abs(q[2]) < reach_cm
                    if ok and prev is not None and f not in cuts and prev * q[2] < 0 and abs(prev - q[2]) < reach_cm * 1.7: out.setdefault((ln, f), set()).add(cn)
                    prev = q[2] if ok else None
    ev = []
    for (ln, f), cs in sorted(out.items()):
        if ev and ev[-1][1] == ln and f - ev[-1][3] <= 6: ev[-1][2].update(cs); ev[-1][3] = f
        else: ev.append([f, ln, set(cs), f])
    return sorted((e[0], "/".join(sorted(e[2])), e[1]) for e in ev)


def group_chains(bones, patterns):
    """用正则把骨骼分成发束：每条正则要有一个数字组 (?P<n>\\d+)，其余部分相同的算同一束，按数字排序"""
    out = {}
    for p in patterns:
        rx = re.compile(p)
        for i, b in enumerate(bones):
            m = rx.fullmatch(b)
            if not m: continue
            s, e = m.span("n"); out.setdefault(b[:s] + "#" + b[e:], []).append((int(m["n"]), i))
    return {k: [i for _, i in sorted(v)] for k, v in out.items() if len(v) > 1}
