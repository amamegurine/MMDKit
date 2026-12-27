# mmdkit/vmd.py — VMD 镜头读取、分镜、MMD→UE 坐标换算（纯 Python）
#
# VMD 结构：头 30 字节 + 模型名（"Vocaloid Motion Data 0002" 为 20 字节，旧版 10 字节）
#   → 骨骼帧（111 字节/个）→ 表情帧（23 字节/个）→ 镜头帧（61 字节/个）→ …
#   镜头帧：帧号 u32，距离 f32，目标点 3f，旋转 3f（弧度），插值 24 字节，视角 u32，透视 u8
# 插值：24 字节 = X/Y/Z/旋转/距离/FOV 六条曲线 × 4 字节，顺序为 x1,x2,y1,y2。
#   曲线属于「到达的关键帧」；给定归一化时间 u，先反解 Bezier 的 x(t)=u，再取 y(t) 作为插值权重。
#   相邻 1 个 MMD 帧的关键帧视为硬切：区间中间采样保持前一帧，到后一关键帧时瞬切。
import math
import struct



def curve_is_linear(b4):
    x1, x2, y1, y2 = b4
    return x1 == y1 and x2 == y2


def bezier_weight(b4, u):
    """VMD 四字节控制点在时间 u 的权重；线性曲线走精确快速路径。"""
    x1, x2, y1, y2 = b4
    u = max(0.0, min(1.0, float(u)))
    if x1 == y1 and x2 == y2:
        return u
    x1, x2, y1, y2 = (max(0, min(127, v)) / 127.0 for v in (x1, x2, y1, y2))
    lo, hi = 0.0, 1.0
    for _ in range(40):
        t = (lo + hi) * 0.5
        s = 1.0 - t
        x = 3.0 * s * s * t * x1 + 3.0 * s * t * t * x2 + t * t * t
        if x < u:
            lo = t
        else:
            hi = t
    t = (lo + hi) * 0.5
    s = 1.0 - t
    return 3.0 * s * s * t * y1 + 3.0 * s * t * t * y2 + t * t * t


def read_camera(path, report=None):
    with open(path, "rb") as fh:
        d = fh.read()
    if not d.startswith(b"Vocaloid Motion Data"):
        raise ValueError(f"不是 VMD 文件：{path}")
    try:
        p = 30 + (20 if b"0002" in d[:30] else 10)
        nb = struct.unpack_from("<I", d, p)[0]; p += 4 + nb * 111
        nm = struct.unpack_from("<I", d, p)[0]; p += 4 + nm * 23
        nc = struct.unpack_from("<I", d, p)[0]; p += 4
    except struct.error:
        raise ValueError(f"VMD 文件被截断（读不到镜头段）：{path}")
    if p + nc * 61 > len(d):
        raise ValueError(f"VMD 文件被截断：声明 {nc} 个镜头关键帧，但文件只剩 {max(0, len(d) - p)} 字节：{path}")
    if nc == 0:
        raise ValueError(f"VMD 里没有镜头关键帧（可能是动作 VMD 而不是镜头 VMD）：{path}")
    keys, nonlinear = [], 0
    for _ in range(nc):
        fr, dist, x, y, z, rx, ry, rz = struct.unpack_from("<I7f", d, p)
        interp = d[p + 32:p + 56]
        fov = struct.unpack_from("<I", d, p + 56)[0]
        persp = d[p + 60]
        # 每条曲线 4 字节；全部等于线性默认值才算线性
        if not all(curve_is_linear(interp[i:i + 4]) for i in range(0, 24, 4)):
            nonlinear += 1
        keys.append(dict(frame=fr, dist=dist, target=(x, y, z), rot=(rx, ry, rz), fov=fov,
                         perspective=persp, interp=interp))
        p += 61
    keys.sort(key=lambda k: k["frame"])
    if report is not None:
        report.info(f"VMD 镜头：{len(keys)} 个关键帧，帧 {keys[0]['frame'] if keys else '-'}～{keys[-1]['frame'] if keys else '-'}")
        if nonlinear:
            report.info(f"VMD 插值：{nonlinear} 个非线性镜头关键帧，使用 MMD Bezier 精确采样")
    return keys, nonlinear


def sample(keys, f):
    """按 VMD 各通道 Bezier 曲线采样，返回 (dist, target, rot, fov)。"""
    if f <= keys[0]["frame"]:
        k = keys[0]; return k["dist"], k["target"], k["rot"], k["fov"]
    if f >= keys[-1]["frame"]:
        k = keys[-1]; return k["dist"], k["target"], k["rot"], k["fov"]
    lo, hi = 0, len(keys) - 1
    while hi - lo > 1:
        m = (lo + hi) // 2
        if keys[m]["frame"] <= f:
            lo = m
        else:
            hi = m
    a, b = keys[lo], keys[hi]
    if f == a["frame"]:
        return a["dist"], a["target"], a["rot"], a["fov"]
    span = b["frame"] - a["frame"]
    if span <= 1:
        return a["dist"], a["target"], a["rot"], a["fov"]
    u = (f - a["frame"]) / span
    ip = b.get("interp") or bytes((20, 107, 20, 107)) * 6
    weights = [bezier_weight(ip[i:i + 4], u) for i in range(0, 24, 4)]
    lerp = lambda x, y, w: x + (y - x) * w
    return (
        lerp(a["dist"], b["dist"], weights[4]),
        tuple(lerp(a["target"][i], b["target"][i], weights[i]) for i in range(3)),
        tuple(lerp(a["rot"][i], b["rot"][i], weights[3]) for i in range(3)),
        lerp(a["fov"], b["fov"], weights[5]),
    )


def detect_cuts(keys, gap=1, remove=()):
    """MMD 里「硬切」= 相邻两帧都有关键帧。返回镜头列表 [(起, 止)]（含两端）。remove = 故意合并掉的切点"""
    end = keys[-1]["frame"]
    cuts = sorted({b["frame"] for a, b in zip(keys, keys[1:]) if b["frame"] - a["frame"] == gap} - set(remove))
    bounds = [0] + cuts + [end + 1]
    return [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]


# 疑似切镜的判断：只提醒，不改镜头
JUMP_DEG = 10.0      # 画面变化超过这么多「度」才算大
JUMP_RATIO = 2.0     # 还要比前后每帧的变化大这么多倍；快速甩镜头前后也在动，不算
MAX_GAP = 3          # 关键帧最多隔几帧还可能是切镜；再长的多半是真的在甩镜头
BAKED_RUN = 5        # 连着这么多个逐帧关键帧，才可能是烘焙过的镜头
BAKED_DEG = 5.0      # 逐帧的变化多半小于这个值才算烘焙；每帧都大变的是故意做的闪切


def _view(s):
    dist, tgt, (rx, ry, _), fov = s
    vd = (-math.sin(ry) * math.cos(rx), math.sin(rx), math.cos(ry) * math.cos(rx))
    return tuple(tgt[i] + vd[i] * dist for i in range(3)), vd, abs(dist), fov


def view_change(a, b):
    """两个镜头状态（sample 的返回值）差多少，折成度：朝向、机位（相对拍摄距离）、视角里取最大的。滚转不算"""
    p, v, da, fa = _view(a)
    q, w, db, fb = _view(b)
    turn = math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(v, w))))))
    move = math.degrees(math.atan2(math.dist(p, q), max(min(da, db), 10.0)))
    return max(turn, move, abs(fa - fb))


def suspect_cuts(keys, remove=()):
    """按「关键帧只差 1 帧 = 切镜」判断时可能出错的地方，帧号都是 VMD 帧。返回 (missed, baked)：
    missed = [(前, 后, 变化度数)]：两个关键帧隔 2～MAX_GAP 帧，画面却突然大变，可能是漏掉的切镜
    baked  = [(起, 止, 误当成切镜的帧数, [像真切镜的帧])]：逐帧都有关键帧，几乎每帧都会被当成切镜"""
    st = [(k["dist"], k["target"], k["rot"], k["fov"]) for k in keys]
    fr = [k["frame"] for k in keys]
    cuts = {b for a, b in zip(fr, fr[1:]) if b - a == 1}
    missed = []
    for i in range(len(fr) - 1):
        a, b = fr[i], fr[i + 1]
        if not 2 <= b - a <= MAX_GAP: continue
        d = view_change(st[i], st[i + 1])
        near = [view_change(sample(keys, a - 1), st[i])] if i and a not in cuts else []
        near += [view_change(st[i + 1], sample(keys, b + 1))] if i + 2 < len(fr) and b + 1 not in cuts else []
        if d > JUMP_DEG and d / (b - a) > JUMP_RATIO * max(near, default=0.0): missed.append((a, b, d))
    baked, i = [], 0
    while i < len(fr):
        j = i
        while j + 1 < len(fr) and fr[j + 1] - fr[j] == 1: j += 1
        if j - i + 1 >= BAKED_RUN:
            ch = [view_change(st[n], st[n + 1]) for n in range(i, j)]
            if sorted(ch)[len(ch) // 2] < BAKED_DEG:
                real = [fr[i + n + 1] for n, d in enumerate(ch) if d > JUMP_DEG
                        and d > JUMP_RATIO * max(ch[max(n - 1, 0):n] + ch[n + 1:n + 2], default=0.0)]
                wrong = set(fr[i + 1:j + 1]) - set(real) - set(remove)
                if wrong: baked.append((fr[i], fr[j], len(wrong), real))
        i = j + 1
    return missed, baked


def report_suspect_cuts(keys, report, remove=()):
    """把 suspect_cuts 的结果写成警告。只提醒，不改镜头"""
    missed, baked = suspect_cuts(keys, remove)
    report.error_many("疑似漏掉的切镜（VMD 帧）", [f"{a}→{b}（变化 {d:.0f} 度）" for a, b, d in missed],
                      "只有关键帧相差 1 帧才当成切镜，这几处隔了 2～3 帧，现在会连续移动过去。是切镜就在 MMD 里把两个关键帧挪到相邻两帧；"
                      "是快速甩镜头就不用管", limit=20, level="warn")
    if baked:
        real = [f for b in baked for f in b[3]]
        report.error_many("镜头逐帧都有关键帧（多半烘焙过），几乎每帧都会被当成切镜；VMD 帧段", [f"{a}～{b}（误判 {n} 帧）" for a, b, n, _ in baked],
                          f"请换没有烘焙过的镜头文件。按画面变化看，这些段里像真切镜的有 {len(real)} 处"
                          + (f"：{'、'.join(map(str, real[:30]))}{' …' if len(real) > 30 else ''}" if real else ""), level="warn")


def scaled_shots(keys, sequence_fps, vmd_fps=30.0, remove=(), merged_out=None):
    """把 MMD 帧域中的切点换算成 Sequencer 帧域，返回含两端的镜头区间。
    换算规则见 timeline.py（有理数 ceil；整数倍率时与按倍率相乘完全相同）。
    merged_out：传入列表时，填入因帧率太低而合并掉的切点 [(vmd 帧, 序列帧)]"""
    from .timeline import shots_from_cuts
    if not keys:
        raise ValueError("VMD 里没有镜头关键帧")
    if sequence_fps <= 0 or vmd_fps <= 0:
        raise ValueError("帧率必须大于 0")
    cut_frames = {b["frame"] for a, b in zip(keys, keys[1:]) if b["frame"] - a["frame"] == 1}
    cut_frames -= set(remove)
    shots, merged = shots_from_cuts(cut_frames, keys[-1]["frame"], sequence_fps, vmd_fps)
    if merged_out is not None:
        merged_out.extend(merged)
    return shots


class AxisMap:
    """MMD → UE 坐标：UE.X = sx*MMD[ix]，UE.Y = sy*MMD[iy]，UE.Z = MMD.y；再乘 scale、加 origin。
    默认值（ix=0, sx=1, iy=2, sy=-1）只是起点；UE 内脚本会用骨骼实测位置校准（ue/camera.py）"""
    def __init__(self, scale=8.0, origin=(0.0, 0.0, 0.0), ix=0, sx=1.0, iy=2, sy=-1.0, roll_sign=1.0):
        self.scale, self.origin = scale, origin
        self.ix, self.sx, self.iy, self.sy, self.roll_sign = ix, sx, iy, sy, roll_sign

    def vec(self, v):
        return (self.sx * v[self.ix], self.sy * v[self.iy], v[1])

    def point(self, v):
        m = self.vec(v)
        return tuple(self.origin[i] + m[i] * self.scale for i in range(3))

    def mirrored(self):
        return (-self.sx * self.sy if self.ix == 0 else self.sx * self.sy) < 0


def rotator_basis(pitch, yaw, roll):
    """UE FRotator 对应的 Forward/Right/Up 三个世界方向。"""
    p, y, r = map(math.radians, (pitch, yaw, roll))
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    forward = (cp * cy, cp * sy, sp)
    right = (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp)
    up = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    return forward, right, up


def _through_basis(v, basis):
    return tuple(v[0] * basis[0][i] + v[1] * basis[1][i] + v[2] * basis[2][i] for i in range(3))


def anchor_point(point, anchor):
    """anchor=(location, (pitch,yaw,roll), scale)，把角色局部点变换到世界。"""
    location, rotation, scale = anchor
    v = tuple(point[i] * scale[i] for i in range(3))
    w = _through_basis(v, rotator_basis(*rotation))
    return tuple(w[i] + location[i] for i in range(3))


def anchor_pose(position, rotation, anchor):
    """把局部相机 (位置, (roll,pitch,yaw)) 变换到角色 Actor 世界空间。"""
    roll, pitch, yaw = rotation
    camera_basis = rotator_basis(pitch, yaw, roll)
    actor_basis = rotator_basis(*anchor[1])
    forward = _through_basis(camera_basis[0], actor_basis)
    up = _through_basis(camera_basis[2], actor_basis)
    world_pitch = math.degrees(math.asin(max(-1.0, min(1.0, forward[2]))))
    world_yaw = math.degrees(math.atan2(forward[1], forward[0]))
    # Right = Up x Forward; UE roll is recovered around the resulting forward axis.
    right = (up[1] * forward[2] - up[2] * forward[1],
             up[2] * forward[0] - up[0] * forward[2],
             up[0] * forward[1] - up[1] * forward[0])
    world_roll = math.degrees(math.atan2(-right[2], up[2]))
    return anchor_point(position, anchor), (world_roll, world_pitch, world_yaw)


def camera_pose(keys, f, axes, sensor_h_mm):
    """返回 (UE 位置, (roll, pitch, yaw) 度, 焦距 mm)"""
    dist, tgt, rot, fov = sample(keys, f)
    rx, ry, rz = rot
    vd = (-math.sin(ry) * math.cos(rx), math.sin(rx), math.cos(ry) * math.cos(rx))     # MMD 视线方向
    cam = tuple(tgt[j] + vd[j] * dist for j in range(3))                                 # dist < 0：相机在目标前方
    u = axes.vec(vd)
    yaw = math.degrees(math.atan2(u[1], u[0]))
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, u[2]))))
    det = -1.0 if axes.mirrored() else 1.0
    roll = -axes.roll_sign * det * math.degrees(rz)
    focal = (sensor_h_mm / 2) / math.tan(math.radians(max(fov, 1)) / 2)
    return axes.point(cam), (roll, pitch, yaw), focal
