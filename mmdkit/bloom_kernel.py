# mmdkit/bloom_kernel.py — 卷积泛光核生成 + 最小 EXR 写出（纯 Python）
#   参数全部由 Style Profile [post.bloom.kernel] 提供：
#   core（不扩散）+ diffusion（宽高斯柔光）+ star（N 条细光芒，长度/角度可调），能量归一化
import math
import struct


def make_kernel(n=512, diffusion=0.01, diff_radius=0.02, star=0.0, star_length=0.05, star_angle=0.0, star_rays=4):
    c = n / 2.0
    sig = diff_radius * n
    rays = max(0, int(star_rays) // 2)
    dirs = [(math.cos(math.radians(star_angle + 180.0 / rays * i)), math.sin(math.radians(star_angle + 180.0 / rays * i)))
            for i in range(rays)] if star > 0 and rays else []
    core = [0.0] * (n * n); diff = [0.0] * (n * n); st = [0.0] * (n * n)
    for y in range(n):
        dy = y + 0.5 - c
        for x in range(n):
            dx = x + 0.5 - c
            r2 = dx * dx + dy * dy; i = y * n + x
            if r2 < 1.0: core[i] = 1.0
            diff[i] = math.exp(-r2 / (2 * sig * sig)) if sig > 0 else 0.0
            if dirs:
                r = math.sqrt(r2); s = 0.0
                for ux, uy in dirs:
                    dd = abs(dx * uy - dy * ux)
                    if dd < 2.5:
                        fade = max(0.0, 1.0 - r / (star_length * n)) ** 2
                        s += math.exp(-dd * dd / 0.6) * fade / (1.0 + r / (0.02 * n))
                st[i] = s
    sc, sd, ss = sum(core), (sum(diff) or 1.0), (sum(st) or 1.0)
    w_core = 1.0 - diffusion - star
    out = [w_core * core[i] / sc + diffusion * diff[i] / sd + star * st[i] / ss for i in range(n * n)]
    k = 30000.0 / max(out)
    return [v * k for v in out]


def write_exr(path, n, vals):
    """无压缩 scanline EXR（半精度 B/G/R 三通道相同）"""
    def attr(name, typ, data): return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<i", len(data)) + data
    ch = b"".join(c.encode() + b"\0" + struct.pack("<iB3xii", 1, 0, 1, 1) for c in "BGR") + b"\0"
    box = struct.pack("<iiii", 0, 0, n - 1, n - 1)
    hdr = (b"\x76\x2f\x31\x01" + struct.pack("<i", 2) + attr("channels", "chlist", ch)
           + attr("compression", "compression", b"\0") + attr("dataWindow", "box2i", box)
           + attr("displayWindow", "box2i", box) + attr("lineOrder", "lineOrder", b"\0")
           + attr("pixelAspectRatio", "float", struct.pack("<f", 1.0))
           + attr("screenWindowCenter", "v2f", struct.pack("<ff", 0, 0))
           + attr("screenWindowWidth", "float", struct.pack("<f", 1.0)) + b"\0")
    line = n * 2 * 3
    start = len(hdr) + 8 * n
    offs = b"".join(struct.pack("<Q", start + y * (8 + line)) for y in range(n))
    body = bytearray()
    for y in range(n):
        half = struct.pack("<%de" % n, *[min(v, 65000.0) for v in vals[y * n:(y + 1) * n]])
        body += struct.pack("<ii", y, line) + half * 3
    with open(path, "wb") as f:
        f.write(hdr + offs + bytes(body))
