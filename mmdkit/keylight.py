# mmdkit/keylight.py — 按镜头挑主光方向：让脸在每个镜头里都受光（纯 Python，离线可测）
#   输入都在 UE 世界坐标：每帧的脸朝向、镜头朝向。输出每个镜头的 (yaw, pitch)，相对镜头，和 lighting.shot_overrides 的含义相同。
import math

YAWS = (-105, -85, -65, -52, -40, -30, 30, 40, 52, 65, 85, 105)
PITCHES = (-20, -30, -38)


def _unit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return tuple(x / n for x in v)


def _dot(a, b): return sum(x * y for x, y in zip(a, b))


def face_direction(eye_l, eye_r, head, neck):
    """脸的朝向：两眼连线 × 头颈方向，取从头骨指向眼睛的那一侧"""
    r, u = [b - a for a, b in zip(eye_l, eye_r)], [a - b for a, b in zip(head, neck)]
    f = _unit((r[1] * u[2] - r[2] * u[1], r[2] * u[0] - r[0] * u[2], r[0] * u[1] - r[1] * u[0]))
    mid = [(a + b) / 2 - h for a, b, h in zip(eye_l, eye_r, head)]
    return f if _dot(f, mid) >= 0 else tuple(-x for x in f)


def light_vector(cam_fwd, yaw, pitch):
    y, p = math.atan2(cam_fwd[1], cam_fwd[0]) + math.radians(yaw), math.radians(pitch)
    return (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), math.sin(p))


def plan_shot(samples, prefer_side=0, yaws=YAWS, pitches=PITCHES):
    """samples：[(脸朝向, 镜头朝向)]，同一个镜头里抽几帧。
    prefer_side：+1 / -1 时，差不多好的角度里优先这一侧（场景里光源所在的一侧）。
    返回 dict(yaw, pitch, face=最差一帧脸的受光 -1～1, seen=脸有多正对镜头 0～1)。
    打分：脸受光（侧脸、背影时占比降低）+ 身体受光 - 正面平光；最差的一帧占六成。
          太正（|yaw| ≤ 30）没有立体感、太侧（> 65）半边脸黑，各扣一点"""
    if not samples: raise ValueError("这个镜头没有样本帧")
    best = None
    for yo in yaws:
        for po in pitches:
            score, lit, seen = [], [], []
            for face, cam in samples:
                L = light_vector(cam, yo, po); body = _unit((face[0], face[1], 0.0))
                f, b, s = -_dot(face, L), -_dot(body, L), max(0.0, -_dot(face, cam))
                flat = cam[0] * L[0] + cam[1] * L[1]                      # 光和视线同方向 = 正面平光
                score.append(min(f, .8) * (.35 + .65 * s) + .35 * min(b, .8) - .45 * flat); lit.append(f); seen.append(s)
            v = .6 * min(score) + .4 * sum(score) / len(score) + (.10 if yo * prefer_side > 0 else 0) - (.05 if abs(yo) <= 30 else .12 if abs(yo) > 65 else 0)
            if best is None or v > best[0]: best = (v, yo, po, min(lit), sum(seen) / len(seen))
    return dict(yaw=float(best[1]), pitch=float(best[2]), face=best[3], seen=best[4])


def to_toml(plan, light=None):
    """light：主光的标签。写上以后只有它按镜头换角度，补光不动"""
    only = f', lights = ["{light}"]' if light else ""
    return "[style_overrides.lighting.shot_overrides]\n" + "".join(f'"{s}" = {{ yaw = {p["yaw"]:.1f}, pitch = {p["pitch"]:.1f}{only} }}\n' for s, p in sorted(plan.items()))
