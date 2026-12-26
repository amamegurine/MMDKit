# tools/contact_sheet.py — 把 stills 步骤出的小图排成一页 HTML，并量每张脸的亮度（不需要 UE）
#
# 用法：
#   py -X utf8 tools/contact_sheet.py <小图文件夹> [--project project.toml] [--cols 4] [--limit 60] [--out 文件.html]
#     --project  页面上多写时间和镜头号（硬切取 camera.cuts 或镜头 VMD）
#     --limit    脸的亮度（0～255）低于它就标红
# 只用相对链接引用原图，不缩放、不复制图片。
# 脸的亮度：要有 alone_ / empty_ 两张图（stills --alone）。按镜头参数把头骨位置投到画面上，取脸附近的方框，
#   框里两张图差别大的像素算角色，其中像皮肤的像素取亮度中位数。皮肤像素太少（背对、被头发挡住）记为「不确定」。
import glob
import html
import json
import math
import os
import struct
import sys
import urllib.parse
import zlib
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mmdkit.image import read_png, ImageError              # noqa: E402
from mmdkit.config.loader import load_project              # noqa: E402
from check_takes import parse_args, camera_cuts            # noqa: E402

FACE_UP_CM = 5.5       # 头骨在后脑勺下沿，脸中心高一些
FACE_HALF_CM = 8.5
MIN_FACE_PX = 6
DIFF = 14
MIN_SKIN = 12          # 皮肤像素少于这个数、或少于框面积的 MIN_SKIN_PART，算不确定
MIN_SKIN_PART = .05


def project_face(camera, head, size):
    """camera：[位置 xyz, 前 xyz, 上 xyz, 水平视角]。返回像素方框 (x0, y0, x1, y1)（不含右下）；
    在镜头后面、太小或在画面外返回 None。UE 是左手系：右 = 上 × 前"""
    pos, f, u = camera[0:3], camera[3:6], camera[6:9]
    r = (u[1] * f[2] - u[2] * f[1], u[2] * f[0] - u[0] * f[2], u[0] * f[1] - u[1] * f[0])
    d = (head[0] - pos[0], head[1] - pos[1], head[2] + FACE_UP_CM - pos[2])
    depth = sum(a * b for a, b in zip(d, f))
    if depth <= 1.0:
        return None
    w, h = size
    focal = (w / 2) / math.tan(math.radians(camera[9]) / 2)
    x = w / 2 + focal * sum(a * b for a, b in zip(d, r)) / depth
    y = h / 2 - focal * sum(a * b for a, b in zip(d, u)) / depth
    half = focal * FACE_HALF_CM / depth
    if 2 * half < MIN_FACE_PX:
        return None
    box = (max(0, int(x - half)), max(0, int(y - half)), min(w, int(math.ceil(x + half))), min(h, int(math.ceil(y + half))))
    return box if box[2] > box[0] and box[3] > box[1] else None


def _rows(path, y0, y1):
    """只解出 [y0, y1) 行：返回 {行号: (bytearray, 每像素字节数)}。8bit RGB / RGBA 以外的格式整张读"""
    with open(path, "rb") as fh:
        d = fh.read()
    if d[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError("不是 PNG")
    p, idat, head = 8, [], None
    while p + 8 <= len(d):
        n, typ = struct.unpack_from(">I4s", d, p)
        if typ == b"IHDR": head = struct.unpack(">IIBBBBB", d[p + 8:p + 8 + n])
        elif typ == b"IDAT": idat.append(d[p + 8:p + 8 + n])
        p += 12 + n
    if head is None:
        raise ImageError("PNG 没有 IHDR")
    w, h, depth, ctype, _, _, interlace = head
    if depth != 8 or interlace or ctype not in (2, 6):
        img = read_png(path)
        return {y: (bytearray(v for px in img.pixels[y * w:(y + 1) * w] for v in px), 4) for y in range(y0, min(y1, img.h))}
    bpp = 3 if ctype == 2 else 4
    stride = w * bpp + 1
    y1 = min(y1, h)
    raw = zlib.decompressobj().decompress(b"".join(idat), stride * y1)
    if len(raw) < stride * y1:
        raise ImageError("PNG 数据被截断")
    first = min(y0, y1 - 1)
    while first > 0 and raw[first * stride] > 1:          # 过滤方式 0 / 1 不依赖上一行，从这种行开始解
        first -= 1
    prev, out = bytearray(w * bpp), {}
    for y in range(first, y1):
        ft = raw[y * stride]
        line = bytearray(raw[y * stride + 1:(y + 1) * stride])
        if ft == 1:
            for i in range(bpp, len(line)): line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif ft == 3:
            for i in range(len(line)): line[i] = (line[i] + ((line[i - bpp] if i >= bpp else 0) + prev[i]) // 2) & 255
        elif ft == 4:
            for i in range(len(line)):
                a, b, c = (line[i - bpp] if i >= bpp else 0), prev[i], (prev[i - bpp] if i >= bpp else 0)
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        if y >= y0: out[y] = (line, bpp)
        prev = line
    return out


def face_luma(alone, empty, box):
    """alone / empty：_rows 的结果。返回皮肤像素亮度中位数（0～255），不确定返回 None"""
    x0, y0, x1, y1 = box
    values = []
    for y in range(y0, y1):
        (a, na), (e, ne) = alone[y], empty[y]
        for x in range(x0, x1):
            r, g, b = a[x * na:x * na + 3]
            q = e[x * ne:x * ne + 3]
            if max(abs(r - q[0]), abs(g - q[1]), abs(b - q[2])) <= DIFF:
                continue
            if r >= g >= b - 14 and r - b < 95 and r > 45:
                values.append(.2126 * r + .7152 * g + .0722 * b)
    if len(values) < max(MIN_SKIN, MIN_SKIN_PART * (x1 - x0) * (y1 - y0)):
        return None
    values.sort()
    n = len(values)
    return (values[(n - 1) // 2] + values[n // 2]) / 2


def measure(job):
    """(文件夹, 一帧的记录, 画面尺寸) → ({角色: 亮度或 None}, 错误说明)。子进程里跑"""
    folder, row, size = job
    if not row.get("alone") or not row.get("empty"):
        return {}, None
    boxes = {}
    for name, a in row.get("actors", {}).items():
        if a.get("visible") and a.get("head"):
            box = project_face(row["camera"], a["head"], size)
            if box: boxes[name] = box
    if not boxes:
        return {}, None
    y0, y1 = min(b[1] for b in boxes.values()), max(b[3] for b in boxes.values())
    try:
        alone = _rows(os.path.join(folder, row["alone"]), y0, y1)
        empty = _rows(os.path.join(folder, row["empty"]), y0, y1)
        return {n: face_luma(alone, empty, b) for n, b in boxes.items()}, None
    except (OSError, ImageError, zlib.error, KeyError, ValueError) as e:
        return {}, f"读不了对照图：{e}"


def load_stills(folder):
    """返回 [(帧记录, 画面尺寸)]，按帧排序；同一帧出现在几个文件里时取最新的"""
    rows = {}
    for p in sorted(glob.glob(os.path.join(glob.escape(folder), "stills_*.json")), key=os.path.getmtime):
        with open(p, encoding="utf-8") as fh:
            s = json.load(fh)
        for r in s["frames"]:
            rows[r["frame"]] = (r, s["size"])
    return [rows[f] for f in sorted(rows)]


def link(path, base):
    try:
        rel = os.path.relpath(path, base).replace(os.sep, "/")
    except ValueError:                       # 不在同一个盘
        return "file:///" + urllib.parse.quote(path.replace(os.sep, "/"), safe="/:")
    return urllib.parse.quote(rel)


def page(title, cells, cols, limit):
    """cells：[dict(frame, src, note, actors, faces, value, error)]"""
    out = ["<!doctype html>", '<html lang="zh-CN"><meta charset="utf-8">', f"<title>{html.escape(title)}</title>",
           "<style>body{font-family:sans-serif;background:#222;color:#ddd;margin:12px}"
           f".g{{display:grid;grid-template-columns:repeat({cols},1fr);gap:8px}}"
           "figure{margin:0;border:3px solid transparent}img{width:100%;display:block}figcaption{font-size:13px;padding:2px}"
           "figure.dark{border-color:#e33}figure.dark figcaption{color:#f77}</style>",
           f"<h1>{html.escape(title)}</h1><p>脸的亮度 0～255，低于 {limit:g} 标红。</p>", '<div class="g">']
    for c in cells:
        dark = c["value"] is not None and c["value"] < limit
        faces = "，".join(f"{n} {'不确定' if v is None else f'{v:.0f}'}" for n, v in c["faces"].items())
        text = [f"帧 {c['frame']}{c['note']}", "角色：" + ("、".join(c["actors"]) or "无")]
        if faces: text.append("脸：" + faces)
        if c["error"]: text.append(c["error"])
        src = html.escape(c["src"], quote=True)
        out.append(f'<figure{" class=" + chr(34) + "dark" + chr(34) if dark else ""}><a href="{src}"><img loading="lazy" src="{src}" alt="{c["frame"]}"></a>'
                   f'<figcaption>{"<br>".join(html.escape(t) for t in text)}</figcaption></figure>')
    out.append("</div></html>")
    return "\n".join(out) + "\n"


def main(argv):
    try:
        pos, opt = parse_args(argv, {"--project": None, "--cols": "4", "--limit": "60", "--out": None})
        if len(pos) != 1:
            raise ValueError("需要一个小图文件夹")
        cols, limit = int(opt["--cols"]), float(opt["--limit"])
        if cols < 1:
            raise ValueError("--cols 至少是 1")
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/contact_sheet.py <小图文件夹> [--project project.toml] [--cols 4] [--limit 60] [--out 文件.html]")
        return 2
    folder = os.path.abspath(pos[0])
    stills = load_stills(folder)
    if not stills:
        print(f"{folder} 里没有 stills_*.json（先跑 stills 步骤）"); return 2
    title, fps, cuts = os.path.basename(folder), None, []
    if opt["--project"]:
        cfg = load_project(opt["--project"])
        title, fps = cfg.get("project.name") or title, cfg.get("timing.fps")
        cuts = sorted(camera_cuts(cfg, None)[0])
    jobs = [(folder, r, size) for r, size in stills]
    n = min(8, os.cpu_count() or 1, len(jobs))
    if len(jobs) > 4 and n > 1:
        with ProcessPoolExecutor(n) as pool:
            results = list(pool.map(measure, jobs))
    else:
        results = [measure(j) for j in jobs]
    out = os.path.abspath(opt["--out"] or os.path.join(folder, "contact_sheet.html"))
    cells = []
    for (row, _), (faces, error) in zip(stills, results):
        f = row["frame"]
        note = f"（{f / fps:.2f} 秒）" if fps else ""
        if cuts: note += f"，镜头 {sum(c <= f for c in cuts) + 1}"
        known = [v for v in faces.values() if v is not None]
        picture = os.path.join(folder, row["file"])
        if not os.path.isfile(picture): error = "缺图片文件"
        cells.append(dict(frame=f, src=link(picture, os.path.dirname(out)), note=note, faces=faces, error=error,
                          value=min(known) if known else None,
                          actors=[k for k, a in row.get("actors", {}).items() if a.get("visible")]))
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(page(title, cells, cols, limit))
    measured = sorted((c for c in cells if c["value"] is not None), key=lambda c: c["value"])
    unsure = sum(1 for c in cells if any(v is None for v in c["faces"].values()))
    print(f"{len(cells)} 张 → {out}")
    print(f"量到脸亮度 {len(measured)} 张，低于 {limit:g} 的 {sum(c['value'] < limit for c in measured)} 张，不确定 {unsure} 张")
    for c in measured[:10]:
        print(f"  帧 {c['frame']}：{c['value']:.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
