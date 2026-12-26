# mmdkit/image.py — 极简 PNG / BMP 读取（纯 Python，UE 内置 Python 没有 PIL 时也能用）
#   用途：把 PMX 的 Toon 贴图采样成渐变曲线；统计贴图 alpha（决定 masked / translucent 的参考）
#   支持：PNG 8bit（灰度 / RGB / 调色板 / 灰度+A / RGBA，非隔行）；BMP 8/24/32bit 未压缩
#         DDS 第 0 级 mip：DXT1/3/5（BC1/2/3）、未压缩 24/32bit、A16B16G16R16F（fourCC 113）
#   不支持的格式会抛 ImageError（调用方降级处理，不会静默给出错误数据）
import struct
import zlib


class ImageError(ValueError):
    pass


class Image:
    """pixels: 行优先的 [(r,g,b,a), ...]，0~255；y=0 是图片最上面一行"""
    def __init__(self, w, h, pixels):
        self.w, self.h, self.pixels = w, h, pixels

    def get(self, x, y):
        x = min(max(int(x), 0), self.w - 1); y = min(max(int(y), 0), self.h - 1)
        return self.pixels[y * self.w + x]


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def read_png(path):
    with open(path, "rb") as fh:
        d = fh.read()
    if d[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError("不是 PNG")
    p, idat, plte, trns = 8, b"", None, None
    w = h = depth = ctype = interlace = None
    while p < len(d):
        n, typ = struct.unpack_from(">I4s", d, p)
        body = d[p + 8:p + 8 + n]; p += 12 + n
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif typ == b"PLTE":
            plte = [tuple(body[i:i + 3]) for i in range(0, len(body), 3)]
        elif typ == b"tRNS":
            trns = body
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            break
    if depth != 8 or interlace:
        raise ImageError(f"只支持 8bit 非隔行 PNG（这张 depth={depth} interlace={interlace}）")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if bpp is None:
        raise ImageError(f"不支持的 PNG 颜色类型 {ctype}")
    raw = zlib.decompress(idat)
    stride = w * bpp
    prev = bytearray(stride)
    pixels = []
    for y in range(h):
        ft = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if ft == 1:
            for i in range(bpp, stride): line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride): line[i] = (line[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride): line[i] = (line[i] + ((line[i - bpp] if i >= bpp else 0) + prev[i]) // 2) & 255
        elif ft == 4:
            for i in range(stride): line[i] = (line[i] + _paeth(line[i - bpp] if i >= bpp else 0, prev[i], prev[i - bpp] if i >= bpp else 0)) & 255
        for x in range(w):
            o = x * bpp
            if ctype == 0: v = line[o]; pixels.append((v, v, v, 255))
            elif ctype == 2: pixels.append((line[o], line[o + 1], line[o + 2], 255))
            elif ctype == 3:
                i = line[o]; c = plte[i]
                pixels.append((c[0], c[1], c[2], trns[i] if trns and i < len(trns) else 255))
            elif ctype == 4: v = line[o]; pixels.append((v, v, v, line[o + 1]))
            else: pixels.append((line[o], line[o + 1], line[o + 2], line[o + 3]))
        prev = line
    return Image(w, h, pixels)


def read_bmp(path):
    with open(path, "rb") as fh:
        d = fh.read()
    if d[:2] != b"BM":
        raise ImageError("不是 BMP")
    off = struct.unpack_from("<I", d, 10)[0]
    hsz, w, h, _, bpp, comp = struct.unpack_from("<IiiHHI", d, 14)
    if comp not in (0, 3) or bpp not in (8, 24, 32):
        raise ImageError(f"只支持未压缩 8/24/32bit BMP（这张 {bpp}bit 压缩={comp}）")
    pal = None
    if bpp == 8:
        ncol = struct.unpack_from("<I", d, 46)[0] or 256
        pal = [tuple(d[14 + hsz + i * 4:14 + hsz + i * 4 + 3][::-1]) for i in range(ncol)]
    flip = h > 0; h = abs(h)
    stride = ((w * bpp + 31) // 32) * 4
    rows = []
    for yy in range(h):
        base = off + yy * stride
        row = []
        for x in range(w):
            if bpp == 8: c = pal[d[base + x]]; row.append((c[0], c[1], c[2], 255))
            elif bpp == 24: b, g, r = d[base + x * 3:base + x * 3 + 3]; row.append((r, g, b, 255))
            else: b, g, r, a = d[base + x * 4:base + x * 4 + 4]; row.append((r, g, b, a))
        rows.append(row)
    if flip:
        rows.reverse()                       # BMP 默认从下往上存
    return Image(w, h, [p for row in rows for p in row])


def _rgb565(v):
    r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
    return ((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


def _color_block(blk, four_color_only):
    """blk = 8 字节颜色块 → 16 个 (r,g,b,a)；DXT1 的 c0<=c1 时 index 3 是透明黑"""
    c0, c1, bits = struct.unpack("<HHI", blk)
    a, b = _rgb565(c0), _rgb565(c1)
    if c0 > c1 or four_color_only:
        pal = [a + (255,), b + (255,),
               tuple((2 * a[i] + b[i]) // 3 for i in range(3)) + (255,),
               tuple((a[i] + 2 * b[i]) // 3 for i in range(3)) + (255,)]
    else:
        pal = [a + (255,), b + (255,),
               tuple((a[i] + b[i]) // 2 for i in range(3)) + (255,), (0, 0, 0, 0)]
    return [pal[(bits >> (2 * i)) & 3] for i in range(16)]


def _alpha5(blk):
    a0, a1 = blk[0], blk[1]
    if a0 > a1:
        tab = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    else:
        tab = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
    bits = int.from_bytes(blk[2:8], "little")
    return [tab[(bits >> (3 * i)) & 7] for i in range(16)]


def _alpha3(blk):
    bits = int.from_bytes(blk, "little")
    return [((bits >> (4 * i)) & 15) * 17 for i in range(16)]


def read_dds(path):
    with open(path, "rb") as fh:
        d = fh.read()
    if d[:4] != b"DDS " or len(d) < 128:
        raise ImageError("不是 DDS")
    h, w = struct.unpack_from("<II", d, 12)
    pf_flags, fourcc, bitcount, rm, gm, bm, am = struct.unpack_from("<I4sIIIII", d, 80)
    if w == 0 or h == 0:
        raise ImageError("DDS 尺寸为 0")
    if fourcc == b"DX10":
        raise ImageError("不支持 DX10 扩展头的 DDS（BC4~BC7 等）")
    off = 128
    px = [None] * (w * h)
    if fourcc in (b"DXT1", b"DXT3", b"DXT5"):
        size = 8 if fourcc == b"DXT1" else 16
        bw, bh = (w + 3) // 4, (h + 3) // 4
        if len(d) < off + bw * bh * size:
            raise ImageError("DDS 数据被截断")
        p = off
        for by in range(bh):
            for bx in range(bw):
                if fourcc == b"DXT1":
                    cols = _color_block(d[p:p + 8], False)
                else:
                    al = _alpha5(d[p:p + 8]) if fourcc == b"DXT5" else _alpha3(d[p:p + 8])
                    cols = [(c[0], c[1], c[2], al[i]) for i, c in enumerate(_color_block(d[p + 8:p + 16], True))]
                p += size
                for i in range(16):
                    x, y = bx * 4 + (i & 3), by * 4 + (i >> 2)
                    if x < w and y < h:
                        px[y * w + x] = cols[i]
    elif fourcc == b"q\x00\x00\x00":                        # 113 = D3DFMT_A16B16G16R16F
        if len(d) < off + w * h * 8:
            raise ImageError("DDS 数据被截断")
        vals = struct.unpack_from("<%de" % (w * h * 4), d, off)
        clamp = lambda v: 0 if v != v or v < 0 else (255 if v > 1 else int(v * 255 + 0.5))
        px = [tuple(clamp(vals[i * 4 + k]) for k in range(4)) for i in range(w * h)]
    elif fourcc == b"\x00\x00\x00\x00" and (pf_flags & 0x40) and bitcount in (24, 32):
        bpp = bitcount // 8
        if len(d) < off + w * h * bpp:
            raise ImageError("DDS 数据被截断")
        has_a = bool(pf_flags & 1) and am != 0

        def ch(v, mask):
            if not mask:
                return 255
            sh = (mask & -mask).bit_length() - 1
            n = (mask >> sh).bit_length()
            return ((v & mask) >> sh) * 255 // ((1 << n) - 1)
        for i in range(w * h):
            v = int.from_bytes(d[off + i * bpp:off + (i + 1) * bpp], "little")
            px[i] = (ch(v, rm), ch(v, gm), ch(v, bm), ch(v, am) if has_a else 255)
    else:
        raise ImageError(f"不支持的 DDS 像素格式 fourCC={fourcc!r} bitcount={bitcount} flags={pf_flags:#x}")
    return Image(w, h, px)


def read_image(path):
    with open(path, "rb") as f:
        head = f.read(8)
    if head.startswith(b"\x89PNG"):
        return read_png(path)
    if head.startswith(b"BM"):
        return read_bmp(path)
    if head.startswith(b"DDS "):
        return read_dds(path)
    raise ImageError(f"不支持的图片格式：{path}")


def alpha_stats(img, step=4):
    """返回 (透明像素比例 a<8, 半透明比例 8<=a<248)，按 step 隔点采样"""
    n = t = s = 0
    for y in range(0, img.h, step):
        for x in range(0, img.w, step):
            a = img.pixels[y * img.w + x][3]; n += 1
            if a < 8: t += 1
            elif a < 248: s += 1
    return (t / n, s / n) if n else (0.0, 0.0)


def write_png(path, w, h, rgba):
    """写 8bit RGBA PNG（生成默认贴图用）。rgba = 单一颜色元组，或长度 w*h 的列表"""
    import struct as _s, zlib as _z
    px = [rgba] * (w * h) if isinstance(rgba, tuple) else rgba
    raw = b"".join(b"\0" + bytes(c for p in px[y * w:(y + 1) * w] for c in p) for y in range(h))
    def chunk(t, d): return _s.pack(">I", len(d)) + t + d + _s.pack(">I", _z.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", _s.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", _z.compress(raw)) + chunk(b"IEND", b""))
