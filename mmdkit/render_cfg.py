# mmdkit/render_cfg.py — Movie Render Queue 参数的纯 Python 部分（可离线测试）
TEXTURE_STREAMING = {"none": "NONE", "disabled": "DISABLED", "fully_load": "FULLY_LOAD"}   # EMoviePipelineTextureStreamingMethod: None / Disabled / FullyLoad
SHUTTER_ANGLE_RANGE = (0.0, 360.0)


def motion_blur_current(override, amount, want, tol=1e-4):
    """相机已经 override 且数值与目标一致 → 不需要写（render 步骤幂等，不无谓地弄脏关卡）"""
    try:
        return bool(override) and abs(float(amount) - float(want)) < tol
    except (TypeError, ValueError):
        return False


def motion_blur_amount(shutter_angle):
    """快门角度 → Motion Blur Amount（= 角度 / 360；90° → 0.25）。超出 0～360 报 ValueError"""
    a = float(shutter_angle)
    if not SHUTTER_ANGLE_RANGE[0] <= a <= SHUTTER_ANGLE_RANGE[1]:
        raise ValueError(f"render.shutter_angle = {a} 不在 0～360 之间")
    return a / 360.0


def custom_range(start, end, frame_range, end_inclusive=False):
    """本工具的帧范围是半开区间 [start, end)（与 timing.frame_range 一致）。
    返回写给 MoviePipelineOutputSetting 的 (custom_start_frame, custom_end_frame)：
    默认结束帧不包含（end_inclusive=False 时原样传 end）；若 UE 实测 custom_end_frame 是包含的，设 render.custom_end_inclusive = true
    （会传 end - 1）。校验：整数、start < end、落在播放范围内。错误抛 ValueError"""
    if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) or not isinstance(end, int):
        raise ValueError(f"自定义帧范围 ({start}, {end}) 必须是整数帧")
    if start >= end:
        raise ValueError(f"自定义帧范围 [{start}, {end}) 为空（结束帧不包含，必须大于起始帧）")
    if start < frame_range[0] or end > frame_range[1]:
        raise ValueError(f"自定义帧范围 [{start}, {end}) 超出 timing.frame_range {list(frame_range)}")
    return start, (end - 1 if end_inclusive else end)


def frames_rendered(start, end):
    """半开区间会渲染的帧数；用于检查清单（渲 3 帧的实测）"""
    return end - start
