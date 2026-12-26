# mmdkit/patterns.py — 程序生成的图案（纯 Python，离线可测），全部可以四方连续平铺
#   hatch：Toon Profile 的阴影排线贴图。R 最浅（靠近受光面）→ G → B → A 最深；白 = 不画线
#   noise：明暗交界的扰动（灰度，0.5 = 不偏移）
#   detail：布料织纹 / 皮革颗粒。RG = 切线空间法线 xy（0.5 = 平），B = 粗糙度起伏（0.5 = 不变）
#   gobo ：灯光图案（Light Function），白 = 透光
# 都返回长度 n*n 的 RGBA 列表，交给 image.write_png 写文件。
import math
import random

HATCH = ("lines", "cross", "dots")
DETAIL = ("weave", "leather")
GOBO = ("window", "blinds", "gear", "leaves", "rays")


def _aa(d, w=1.0):
    """有符号距离（像素，正 = 在图形外）→ 0…1 覆盖率"""
    return min(1.0, max(0.0, 0.5 - d / w))


def hatch(kind, n=128, lines=8):
    """lines = 一个平铺周期里的线（点）数；45° 斜线用整数斜率，保证平铺"""
    if kind not in HATCH: raise ValueError(f"未知排线 {kind!r}（可选 {HATCH}）")
    p = n / float(lines); out = []
    # 四档的线宽（占周期的比例）和叠加方式：越深线越粗，A 档几乎涂满
    wid = (0.18, 0.34, 0.50, 0.72)
    for y in range(n):
        for x in range(n):
            u = abs(((x + 0.5 + y + 0.5) % p) - p / 2)
            v = abs(((x + 0.5 - y - 0.5) % p) - p / 2)
            px = []
            for i, w in enumerate(wid):
                if kind == "dots":              # 旋转 45° 的网点
                    cx, cy = (((x + 0.5 + y + 0.5) % p) - p / 2) / math.sqrt(2), (((x + 0.5 - y - 0.5) % p) - p / 2) / math.sqrt(2)
                    ink = _aa(math.hypot(cx, cy) - p / math.sqrt(2) * (0.20 + 0.13 * i))
                else:
                    ink = _aa((u - w * p / 2) / math.sqrt(2))
                    if kind == "cross" and i: ink = max(ink, _aa((v - wid[i - 1] * p / 2) / math.sqrt(2)))
                px.append(int(round(255 * (1 - ink))))
            out.append(tuple(px))
    return out


def noise(n=128, cells=8, octaves=3, seed=1):
    """平铺的值噪声，拉伸到 0…1；不透明灰度"""
    r = random.Random(seed); acc = [0.0] * (n * n); amp = 1.0
    for o in range(octaves):
        c = cells << o; g = [[r.random() for _ in range(c)] for _ in range(c)]
        for y in range(n):
            fy = y * c / n; j = int(fy); ty = fy - j; ty = ty * ty * (3 - 2 * ty)
            for x in range(n):
                fx = x * c / n; i = int(fx); tx = fx - i; tx = tx * tx * (3 - 2 * tx)
                a = g[j % c][i % c] * (1 - tx) + g[j % c][(i + 1) % c] * tx
                b = g[(j + 1) % c][i % c] * (1 - tx) + g[(j + 1) % c][(i + 1) % c] * tx
                acc[y * n + x] += amp * (a * (1 - ty) + b * ty)
        amp *= 0.5
    lo, hi = min(acc), max(acc)
    return [(v, v, v, 255) for v in (int(round(255 * (a - lo) / (hi - lo))) for a in acc)]


def detail(kind, n=128, seed=1):
    if kind not in DETAIL: raise ValueError(f"未知细节 {kind!r}（可选 {DETAIL}）")
    if kind == "weave":                      # 平纹：经纬线一上一下，每根线略有粗细差
        r = random.Random(seed); t = 8; jit = [[r.uniform(-.10, .10) for _ in range(t)] for _ in range(2)]; h = []
        for y in range(n):
            for x in range(n):
                u, v = (x + .5) * t / n, (y + .5) * t / n; i, j = int(u) % t, int(v) % t; a, b = u % 1 - .5, v % 1 - .5
                over = (i + j) % 2 == 0; ac, al = (a, b) if over else (b, a)          # 横截面、沿线方向
                h.append((0.55 + (jit[0][i] if over else jit[1][j])) * math.sqrt(max(0.0, 1 - (ac / .52) ** 2)) * (0.55 + 0.45 * math.cos(math.pi * al)))
    else:                                    # 皮革：平铺的细胞纹，沟是细胞边界
        r = random.Random(seed); c = 11; pt = [[(r.random(), r.random()) for _ in range(c)] for _ in range(c)]; h = []
        for y in range(n):
            for x in range(n):
                u, v = (x + .5) * c / n, (y + .5) * c / n; i, j = int(u), int(v); d = []
                for dj in (-1, 0, 1):
                    for di in (-1, 0, 1):
                        p = pt[(j + dj) % c][(i + di) % c]; d.append(math.hypot(i + di + p[0] - u, j + dj + p[1] - v))
                d.sort(); e = min(1.0, (d[1] - d[0]) * 2.6); h.append(e * e * (3 - 2 * e) * 0.9)
    k = 4.0 if kind == "weave" else 1.5; g = lambda x, y: h[(y % n) * n + x % n]; q = lambda v: int(round(255 * min(1.0, max(0.0, v)))); mean = sum(h) / len(h)
    return [(q(.5 - .5 * k * (g(x + 1, y) - g(x - 1, y))), q(.5 - .5 * k * (g(x, y + 1) - g(x, y - 1))), q(.5 + .5 * (mean - g(x, y))), 255) for y in range(n) for x in range(n)]


def gobo(kind, n=256, seed=1):
    if kind not in GOBO: raise ValueError(f"未知灯光图案 {kind!r}（可选 {GOBO}）")
    r = random.Random(seed); s = 6.0 / n; out = []
    blobs = [(r.random(), r.random(), r.uniform(.03, .09), r.uniform(0, math.pi), r.uniform(.35, .6)) for _ in range(70)] if kind == "leaves" else []
    for y in range(n):
        for x in range(n):
            u, v = (x + 0.5) / n, (y + 0.5) / n; cx, cy = u - 0.5, v - 0.5; rr = math.hypot(cx, cy)
            if kind == "window":             # 尖拱窗：两根竖挺、两道横挡
                w = 0.24; top = -0.08
                inside = max(abs(cx) - w, cy - 0.40) if cy > top else max(math.hypot(abs(cx) + w, cy - top) - 2 * w, -1)
                bars = min(abs(abs(cx) - 0.08), abs(cy - 0.06), abs(cy - 0.24)) - 0.010
                lit = _aa(inside, s) * (1 - _aa(bars, s))
            elif kind == "blinds":
                d = abs(((v * 10) % 1.0) - 0.5) / 10; lit = _aa(d - 0.028, s) * _aa(max(abs(cx), abs(cy)) - 0.46, s)
            elif kind == "gear":
                a = math.atan2(cy, cx); tooth = 0.38 + 0.045 * max(-1.0, min(1.0, 6 * math.cos(12 * a)))
                body = max(rr - tooth, 0.26 - rr); sp = max(abs(math.sin(3 * a)) * rr - 0.028, rr - 0.27)
                hub = max(rr - 0.10, 0.045 - rr); lit = 1 - _aa(min(body, sp, hub), s)
            elif kind == "rays":
                lit = _aa(0.10 - rr, s * 4) * _aa((abs(((math.atan2(cy, cx) / math.pi * 9) % 1.0) - 0.5) - 0.22) * rr * 0.35, s)
            else:
                d = 1.0
                for bx, by, L, a, k in blobs:  # 叶子 = 旋转的椭圆，跨边界平铺
                    qx, qy = (u - bx + .5) % 1 - .5, (v - by + .5) % 1 - .5
                    if abs(qx) > .2 or abs(qy) > .2: continue
                    e, f = qx * math.cos(a) + qy * math.sin(a), -qx * math.sin(a) + qy * math.cos(a)
                    d = min(d, (math.hypot(e, f / k) - L) * k)
                lit = 1 - _aa(d, s * 2)
            q = int(round(255 * lit)); out.append((q, q, q, 255))
    return out
