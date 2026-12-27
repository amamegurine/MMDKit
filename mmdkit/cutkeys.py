# mmdkit/cutkeys.py — 找出切镜前一帧应该「保持」却还在插值的关键帧（纯 Python，离线可测）
#   序列 30 帧、出片 60 帧时，切镜前一帧和切镜那一帧之间会多出一张画面。
#   如果对焦、灯光、参数在这两帧之间是插值的，这张画面就是新旧镜头各一半：糊掉，或者光不对。
#   只挑「跳变」：按切镜前的走势和切镜后的走势都接不上的变化。跨过切镜照常运动的（齿轮、时间、头部位置）不算。
#   不能只比变化的大小：镜头常在切之前猛推，对焦本来就每帧变很多，跳变并不显得更大（2026-12 实测漏掉过）。
RATIO = 1.0          # 超出前后走势的部分，大于平时每帧变化的多少倍才算跳变


def _slope(a, b, held):
    return 0.0 if held or b[0] == a[0] else (b[1] - a[1]) / (b[0] - a[0])


def jumps(keys, cuts, ratio=RATIO):
    """keys = [(帧, 值, 是否保持)]，按帧递增。返回 {帧}：在这些帧上，值会在下一帧（切镜帧）突然改变"""
    out = set()
    for i in range(len(keys) - 1):
        a, b = keys[i], keys[i + 1]; d = b[1] - a[1]
        if b[0] != a[0] + 1 or b[0] not in cuts or abs(d) <= 1e-6: continue
        near = [_slope(keys[i - 1], a, keys[i - 1][2])] if i else []
        near += [_slope(b, keys[i + 2], b[2])] if i + 2 < len(keys) else []
        lo, hi = min(near, default=0.0), max(near, default=0.0)
        if max(lo - d, d - hi) > ratio * max(abs(lo), abs(hi)) + 1e-6: out.add(a[0])
    return out


def to_hold(channels, cuts, ratio=RATIO):
    """channels = {通道: keys}，是同一样东西的几个通道（例如颜色的 RGB、位置的 XYZ）：一个通道跳变，同一帧的其他通道也一起保持。
    返回 {通道: [要改成保持的帧]}，已经是保持的不列"""
    frames = set()
    for ks in channels.values(): frames |= jumps(ks, cuts, ratio)
    out = {}
    for name, ks in channels.items():
        hit = [a[0] for a, b in zip(ks, ks[1:]) if a[0] in frames and b[0] == a[0] + 1 and not a[2]]
        if hit: out[name] = hit
    return out
