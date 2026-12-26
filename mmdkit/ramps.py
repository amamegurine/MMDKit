# mmdkit/ramps.py — Toon 渐变定义 → 曲线点 → UE CurveLinearColor 用的 CSV
#
# Style Profile 里 [ramps.<名字>] 的写法（type 决定字段）：
#   type = "points"   points = [[x, [r,g,b]], ...]                          直接给关键点
#   type = "step"     step, soft, dark = [r,g,b], light = [r,g,b]          两色分界（赛璐璐）
#   type = "bands"    bands = [[边界, [r,g,b]], ..., [1.0, 亮面色]], soft    多段（一号影 / 二号影）
#   type = "texture"  file = "Toon-S.png"（或 "pmx" 由材质自己的 Toon 决定）, axis, samples
#                     axis = "v_top_lit"（默认：竖向，上 = 亮面）| "v_bottom_lit" | "u_right_lit" | "u_left_lit"
# 横轴约定 x = 0（完全背光）→ 1（正对光源），与 UE Toon Profile 渐变的横轴同向。
#   注意：「MMD Toon 贴图哪一端对应受光面」以及「UE 渐变 x 与 N·L 的换算」都需要在 UE 里目视确认
#   （见 docs/ue_validation_checklist.md §2）；axis 参数就是为此留的开关。
import os
from .image import read_image


class RampError(ValueError):
    pass


def _smooth(t):
    t = min(1.0, max(0.0, t)); return t * t * (3 - 2 * t)


def build_points(defn, texture_path=None):
    """返回 [(x, (r,g,b)), ...]，x 递增，线性颜色空间（贴图类型会做 sRGB→线性）"""
    t = defn.get("type")
    if t == "points":
        pts = [(float(x), tuple(float(c) for c in col[:3])) for x, col in defn["points"]]
    elif t == "step":
        a, b = defn["step"] - defn.get("soft", 0.03), defn["step"] + defn.get("soft", 0.03)
        dark, light = defn["dark"], defn.get("light", [1, 1, 1])
        xs = sorted({0.0, max(0.0, a - 0.1), a, (a + b) / 2, b, min(1.0, b + 0.1), 1.0})
        pts = []
        for x in xs:
            k = _smooth((x - a) / (b - a)) if b > a else float(x >= a)
            pts.append((x, tuple(dark[i] + (light[i] - dark[i]) * k for i in range(3))))
    elif t == "bands":
        bands, soft = defn["bands"], defn.get("soft", 0.02)
        pts = [(0.0, tuple(bands[0][1]))]
        for i, (edge, col) in enumerate(bands[:-1]):
            nxt = bands[i + 1][1]
            pts += [(max(0.0, edge - soft), tuple(col)), (min(1.0, edge + soft), tuple(nxt))]
        pts.append((1.0, tuple(bands[-1][1])))
    elif t == "texture":
        path = texture_path or defn.get("file")
        if not path or not os.path.isfile(path):
            raise RampError(f"Toon 贴图不存在：{path}")
        img = read_image(path)
        n = int(defn.get("samples", 17))
        axis = defn.get("axis", "v_top_lit")
        pts = []
        for i in range(n):
            x = i / (n - 1)                       # 0 = 背光，1 = 受光
            if axis == "v_top_lit": px, py = img.w / 2, (1 - x) * (img.h - 1)
            elif axis == "v_bottom_lit": px, py = img.w / 2, x * (img.h - 1)
            elif axis == "u_right_lit": px, py = x * (img.w - 1), img.h / 2
            elif axis == "u_left_lit": px, py = (1 - x) * (img.w - 1), img.h / 2
            else: raise RampError(f"未知 axis {axis}")
            c = img.get(px, py)
            pts.append((x, tuple(srgb_to_linear(c[k] / 255.0) for k in range(3))))
    else:
        raise RampError(f"未知渐变类型 {t!r}")
    pts.sort(key=lambda p: p[0])
    if pts[0][0] > 0: pts.insert(0, (0.0, pts[0][1]))
    if pts[-1][0] < 1: pts.append((1.0, pts[-1][1]))
    return pts


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_csv(points):
    """UE 的 CSV 曲线导入会把第一行当表头 → 第一行重复一次（实测的规避方法）"""
    rows = [f"{x:.4f},{c[0]:.4f},{c[1]:.4f},{c[2]:.4f},1" for x, c in points]
    return "\n".join([rows[0]] + rows) + "\n"


def sample(points, x):
    """线性插值取值（离线预览/测试用）"""
    if x <= points[0][0]: return points[0][1]
    for (x0, c0), (x1, c1) in zip(points, points[1:]):
        if x0 <= x <= x1:
            t = 0.0 if x1 == x0 else (x - x0) / (x1 - x0)
            return tuple(c0[i] + (c1[i] - c0[i]) * t for i in range(3))
    return points[-1][1]
