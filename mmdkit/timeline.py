# mmdkit/timeline.py — 序列时间轴换算（纯 Python，离线可测）
#
# 约定（全工具统一）：
#   - 序列帧率 timing.fps 只支持正整数（24/25/30/48/50/60…）。NTSC 分数帧率（23.976/29.97/59.94）暂不支持，
#     配置检查会直接拒绝，而不是用浮点四舍五入「差不多」地处理。
#   - 帧区间一律是半开区间 [起, 止)，和 Sequencer 的播放范围、Section 范围一致。
#   - VMD 帧 → 序列帧用有理数换算：MMD 第 c 帧开始的新镜头，从「采样时间 ≥ c」的第一个序列帧开始，
#     即 ceil(c × fps / vmd_fps)。整数倍率（30→60）时就是 c×2；非整数倍率（30→24/25）时不会因为四舍五入提前切镜。
#   - 音频：timing.audio_offset_frames = 音频文件第 0 秒对齐到的序列帧，相对 frame_range 起点。
#       0  → 音频从播放范围第一帧开始（音频文件里自带的静音/前奏原样保留）
#       >0 → 音频推迟 N 帧开始
#       <0 → 音频从文件的第 |N| 帧处开始播放（剪掉开头），Section 仍从播放范围第一帧开始
#     它只移动音频，不移动镜头和动作。
import math
from fractions import Fraction


def _frac(x):
    """把 int/float/str 帧率转成精确分数（30.0 → 30，'29.97' → 2997/100）"""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, int):
        return Fraction(x)
    return Fraction(str(x))


def check_fps(fps):
    """返回错误信息；None = 合法"""
    if isinstance(fps, bool) or not isinstance(fps, (int, float)):
        return f"timing.fps = {fps!r} 必须是数字"
    if fps <= 0:
        return f"timing.fps = {fps} 必须大于 0"
    if float(fps) != int(fps):
        return f"timing.fps = {fps} 不是整数：分数帧率（23.976/29.97/59.94）暂不支持"
    return None


def check_frame_range(fr):
    if not (isinstance(fr, (list, tuple)) and len(fr) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in fr)):
        return f"timing.frame_range = {fr!r} 必须是 [起, 止) 两个整数"
    if fr[0] < 0:
        return f"timing.frame_range 起点 {fr[0]} 不能为负"
    if fr[1] <= fr[0]:
        return f"timing.frame_range = {list(fr)}：止必须大于起（半开区间 [起, 止)）"
    return None


def vmd_to_seq_frame(vmd_frame, seq_fps, vmd_fps=30):
    """VMD 帧号 → 第一个采样时间 ≥ 该 VMD 帧的序列帧（精确有理数）"""
    return math.ceil(Fraction(vmd_frame) * _frac(seq_fps) / _frac(vmd_fps))


def seq_to_vmd_time(seq_frame, seq_fps, vmd_fps=30):
    """序列帧 → VMD 帧域里的采样时间（float，供 Bezier 采样）"""
    return float(Fraction(seq_frame) * _frac(vmd_fps) / _frac(seq_fps))


def shots_from_cuts(cut_vmd_frames, last_vmd_frame, seq_fps, vmd_fps=30):
    """VMD 切点（新镜头开始的 VMD 帧）→ 序列镜头 [(起, 止)]（含两端），以及被帧率合并掉的切点。
    返回 (shots, merged)；merged = [(vmd 帧, 序列帧)]：两个切点落在同一序列帧，后一个被合并"""
    end = vmd_to_seq_frame(last_vmd_frame, seq_fps, vmd_fps)
    starts, merged = [0], []
    for c in sorted(set(cut_vmd_frames)):
        f = vmd_to_seq_frame(c, seq_fps, vmd_fps)
        if f <= 0 or f > end:
            continue
        if f == starts[-1]:
            merged.append((c, f)); continue
        starts.append(f)
    bounds = starts + [end + 1]
    return [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1)], merged


def check_shots(shots, min_frames=1):
    """切点单调、无重叠、无空镜头。返回问题列表"""
    out = []
    for i, (a, b) in enumerate(shots):
        if b < a:
            out.append(f"镜头 {i} 区间 {a}～{b} 为空")
        elif b - a + 1 < min_frames:
            out.append(f"镜头 {i} 只有 {b - a + 1} 帧（{a}～{b}）")
        if i and a != shots[i - 1][1] + 1:
            out.append(f"镜头 {i - 1}/{i} 之间不连续（{shots[i - 1][1]} → {a}）")
    return out


def split_at_cuts(shots, cuts):
    """[(起, 止, 其他…)] 在 cuts（硬切帧号）处再切开。单相机的序列只有一段 Camera Cuts，镜头硬切要靠 camera.cuts 给出"""
    out = []
    for s in shots:
        edges = [s[0]] + sorted(c for c in set(cuts or []) if s[0] < c < s[1]) + [s[1]]
        out += [(a, b) + tuple(s[2:]) for a, b in zip(edges, edges[1:])]
    return out


def audio_section(offset_frames, duration_s, seq_fps, frame_range):
    """音频 Section 的 (起, 止, 文件内起始偏移帧)。区间半开、已裁剪到 frame_range。
    duration_s 未知（音频尚未导入）时传 None：止 = frame_range 止"""
    if isinstance(offset_frames, bool) or not isinstance(offset_frames, int):
        raise ValueError(f"timing.audio_offset_frames = {offset_frames!r} 必须是整数帧")
    f0, f1 = frame_range
    if offset_frames >= 0:
        start, skip = f0 + offset_frames, 0
    else:
        start, skip = f0, -offset_frames
    if duration_s is None:
        end = f1
    else:
        total = math.ceil(Fraction(str(float(duration_s))) * _frac(seq_fps))
        end = min(f1, start + max(0, total - skip))
    if start >= f1 or end <= start:
        return None
    return start, end, skip
