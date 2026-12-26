# mmdkit/boneio.py — 录下来的骨骼动作（「一条 take」）的读写和计算（纯 Python，离线可测）
#
# 一条 take = <cache_dir>/takes/<名字>/ 文件夹：
#   <角色>.f32    float32，帧 × 骨骼 × 10：位置 xyz、旋转四元数 xyzw、缩放 xyz，全部相对父骨骼（UE 坐标，厘米）
#   <角色>.json   {"bones": [...], "parents": [父骨骼序号，根 = -1], "first": 起始帧, "count": 帧数}
#   scene.json    {"first": 起始帧, "camera": [[x,y,z, 前xyz, 上xyz, 水平视角]], "actors": {角色: [[x,y,z, qx,qy,qz,qw, 是否显示]]}}
import array
import json
import math
import os
import sys

STRIDE = 10


def quat_mul(a, b):
    """a∘b：先转 b 再转 a（xyzw）"""
    ax, ay, az, aw = a; bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def quat_rotate(q, v):
    x, y, z, w = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx)


class Take:
    def __init__(self, bones, parents, first, data):
        if len(bones) != len(parents):
            raise ValueError("bones 和 parents 数量不同")
        self.bones, self.parents, self.first, self.data = list(bones), list(parents), int(first), data
        self.index = {b: i for i, b in enumerate(self.bones)}
        row = len(self.bones) * STRIDE
        if not row or len(data) % row:
            raise ValueError("数据长度不是整帧（录制中途断了？）")
        self.count = len(data) // row

    @property
    def last(self): return self.first + self.count - 1

    def has(self, start, end):
        """[start, end) 是否都录到了"""
        return self.first <= start and end - 1 <= self.last

    def local(self, frame, bone):
        """frame 超出录制范围时取最近的一帧；bone 是序号"""
        f = min(max(frame - self.first, 0), self.count - 1)
        i = (f * len(self.bones) + bone) * STRIDE
        return tuple(self.data[i:i + STRIDE])

    def positions(self, frame, wanted):
        """{骨骼序号: 组件空间位置}。只沿 wanted 的父链计算"""
        done, out = {}, {}

        def solve(i):
            if i in done: return done[i]
            r = self.local(frame, i); p = self.parents[i]
            if p < 0:
                done[i] = (r[:3], r[3:7], r[7:10])
            else:
                pp, pq, ps = solve(p)
                o = quat_rotate(pq, (r[0] * ps[0], r[1] * ps[1], r[2] * ps[2]))
                done[i] = ((pp[0] + o[0], pp[1] + o[1], pp[2] + o[2]), quat_mul(pq, r[3:7]),
                           (ps[0] * r[7], ps[1] * r[8], ps[2] * r[9]))
            return done[i]
        for i in wanted: out[i] = solve(i)[0]
        return out


def save_take(folder, name, take):
    os.makedirs(folder, exist_ok=True)
    a = take.data if isinstance(take.data, array.array) else array.array("f", take.data)
    if sys.byteorder == "big": a = array.array("f", a); a.byteswap()
    with open(os.path.join(folder, name + ".f32"), "wb") as fh: a.tofile(fh)
    with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as fh:
        json.dump(dict(bones=take.bones, parents=take.parents, first=take.first, count=take.count), fh, ensure_ascii=False)


def load_take(folder, name):
    with open(os.path.join(folder, name + ".json"), encoding="utf-8") as fh: h = json.load(fh)
    p = os.path.join(folder, name + ".f32"); a = array.array("f")
    with open(p, "rb") as fh: a.fromfile(fh, os.path.getsize(p) // 4)
    if sys.byteorder == "big": a.byteswap()
    t = Take(h["bones"], h["parents"], h["first"], a)
    if t.count != h["count"]:
        raise ValueError(f"{p}：应有 {h['count']} 帧，实际 {t.count} 帧")
    return t


def load_scene(folder):
    """合并 scene.json（一次录全部角色）和 scene_<角色>.json（分角色录）。
    同一个角色以最新写的为准；帧范围和最新那份不同的是以前留下的，不用。都没有返回 None"""
    if not os.path.isdir(folder): return None
    names = [n for n in os.listdir(folder) if n == "scene.json" or (n.startswith("scene_") and n.endswith(".json"))]
    out = None
    for p in sorted((os.path.join(folder, n) for n in names), key=lambda p: (-os.stat(p).st_mtime_ns, p)):
        with open(p, encoding="utf-8") as fh: s = json.load(fh)
        if out is None: out = s
        elif s["first"] == out["first"] and len(s["camera"]) == len(out["camera"]): out["actors"] = {**s["actors"], **out["actors"]}
    return out


def pose_distance(a, b):
    """两个局部姿势差多少：位置最大分量差（厘米）和旋转差（2 - 2|dot|）里较大的一个"""
    d = abs(sum(x * y for x, y in zip(a[3:7], b[3:7])))
    return max(max(abs(x - y) for x, y in zip(a[:3], b[:3])), 2 - 2 * min(1.0, d))


def best_shift(want, got, frames, bones, shifts=(-2, -1, 0, 1, 2)):
    """录制和原动画差几帧。want(帧, 骨骼) / got(帧, 骨骼) 返回局部姿势；bones 只放不受物理影响的骨骼。
    用 97% 分位（少数骨骼可能被别的东西带动）。返回 (最佳偏移, {偏移: 误差})：录制的 f + 偏移 帧 = 动画的 f 帧"""
    err = {}
    for s in shifts:
        t = 0.0
        for f in frames:
            d = sorted(pose_distance(want(f, b), got(f + s, b)) for b in bones)
            t += d[int((len(d) - 1) * .97)] if d else 0.0
        err[s] = t / max(1, len(frames))
    return min(err, key=lambda s: (round(err[s], 6), abs(s))), err


def continuous(rows):
    """相邻帧四元数保持同侧（q 和 -q 是同一个旋转，但中间帧插值会绕远路）"""
    out, last = [], None
    for r in rows:
        q = r[3:7]
        if last is not None and sum(x * y for x, y in zip(q, last)) < 0: q = tuple(-x for x in q)
        last = q; out.append(tuple(r[:3]) + tuple(q) + tuple(r[7:10]))
    return out

