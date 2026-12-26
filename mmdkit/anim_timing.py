# mmdkit/anim_timing.py — Sequencer 骨骼动画段：序列帧 → 动画资产内的时间（纯 Python）
#
# 用途：烘焙对焦、接地影、手部轨迹时，直接从动画资产取骨骼姿势（AnimPoseExtensions，快），
#   而不是逐帧推进序列（慢，且会触发场景里的粒子/灯光）。前提是能正确算出「序列第 f 帧 = 动画第几秒」。
# 模型（对应 MovieSceneSkeletalAnimationSection 的参数，单位：秒）：
#   local = (f - section_start) / fps * play_rate
#   有效长度 L = anim_length - start_offset - end_offset
#   loop：local 对 L 取模；不 loop：超出后停在末尾
#   正放：t = start_offset + local
#   倒放：t = anim_length - end_offset - local
# 这是按 UE 段参数含义写的模型，「首循环偏移」等少用字段没有覆盖；
#   UE 内的 ue/anim.py 每次都会抽几帧和「真正推进序列」的结果对比，误差超过阈值就判错（不会静默用错）。
import math


def section_time(f, sec, fps):
    """sec: dict(start, end, anim_length, start_offset=0, end_offset=0, play_rate=1, reverse=False, loop=True)
    返回动画内时间（秒）；f 不在段内返回 None"""
    if not (sec["start"] <= f < sec["end"]):
        return None
    rate = float(sec.get("play_rate", 1.0))
    so, eo = float(sec.get("start_offset", 0.0)), float(sec.get("end_offset", 0.0))
    L = max(1e-6, float(sec["anim_length"]) - so - eo)
    local = (f - sec["start"]) / float(fps) * rate
    if sec.get("loop", True):
        local = local - L * math.floor(local / L + 1e-9)     # 带容差的取模（避免 0.0333/0.0333 浮点误差落到下一圈）
        if local < 0: local = 0.0
    else:
        local = min(max(local, 0.0), L)
    return (float(sec["anim_length"]) - eo - local) if sec.get("reverse") else (so + local)


def frame_to_anim(f, sections, fps):
    """在多个段里找第 f 帧属于哪一段。返回 (段序号, 动画时间秒) 或 (None, None)。
    段重叠时取后加入的段（和 Sequencer 的「上层段优先」一致需在 UE 内验证）"""
    hit = None
    for i, s in enumerate(sections):
        t = section_time(f, s, fps)
        if t is not None:
            hit = (i, t)
    return hit if hit else (None, None)


def signature_fields(sections, actor_transform, extra=None):
    """缓存签名需要覆盖的全部字段（模型、动画、段范围、播放速度、偏移、倒放、循环、角色变换）"""
    return dict(sections=[{k: s.get(k) for k in ("anim", "start", "end", "anim_length", "start_offset", "end_offset",
                                                  "play_rate", "reverse", "loop", "mesh")} for s in sections],
                transform=actor_transform, extra=extra or {})
