# mmdkit/config/validate.py — 配置检查（离线可跑）
#   只检查「结构和取值是否合法」，不判断审美好坏。错误 → Report.error，可疑 → Report.warn
from ..report import Report

ENUMS = {
    "shading.toon_source": {"pmx", "ramp", "none"},
    "shading.edge": {"pmx", "profile", "off"},
    "shading.sphere": {"pmx", "off"},
    "lighting.rig": {"scene_only", "lights"},
    "render.format": {"png", "exr", "jpg", "bmp"},
    "render.aa": {"none", "tsr", "taa", "fxaa", "msaa"},
    "render.shutter_timing": {"open", "center", "close"},
    "render.texture_streaming": {"none", "disabled", "fully_load"},
    "post.bloom.method": {"off", "standard", "convolution"},
    "post.exposure.method": {"manual", "histogram", "basic", "keep"},
}
MODEL_MASTERS = {"toon", "slab", "unlit"}
MODEL_BLENDS = {"opaque", "masked", "translucent", "pmx_auto"}
LIGHT_FOLLOW = {"camera", "world"}
SELECTOR_KEYS = ("label", "tag", "path", "mesh", "label_regex")
PROJECT_REQUIRED = ["project.name", "paths.pmx", "ue.content_root", "ue.skeletal_mesh", "ue.sequence",
                    "actors.character", "timing.fps"]


def _get(d, dotted):
    cur = d
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def validate(cfg, report=None):
    """cfg: ProjectConfig。返回 Report"""
    r = report or Report("配置检查")
    P, S = cfg.project, cfg.style
    for k in PROJECT_REQUIRED:
        if _get(P, k) in (None, "", []):
            r.error(f"项目配置缺少 {k}")
    for k, allowed in ENUMS.items():
        v = _get(S, k)
        if v is not None and v not in allowed:
            r.error(f"Style {k} = {v!r} 不合法（可选 {sorted(allowed)}）")
    # 角色/相机定位必须是明确的标签/路径/Tag，不能靠场景顺序
    for key in ("actors.character",):
        v = _get(P, key)
        if isinstance(v, dict) and not any(v.get(x) for x in SELECTOR_KEYS):
            r.error(f"{key} 需要 {' / '.join(SELECTOR_KEYS)} 其中之一（不允许按场景顺序找第一个）")
        elif not isinstance(v, (dict, str)):
            r.error(f"{key} 必须是 Actor 标签字符串，或 {{label/tag/path/mesh/label_regex = ...}}")
    # 接地影的地面：开了接地影就必须明确 [ground].mode；旧的 actors.floor 正则选择器不再使用
    from ..ground import validate_ground
    cs_on = bool((_get(S, "post.contact_shadow") or {}).get("enabled"))
    for msg in validate_ground(P.get("ground"), cs_on)[1]:
        r.error(msg)
    if _get(P, "actors.floor") is not None:
        r.warn("actors.floor 已不再使用（原先按正则猜地面，会选到路标）：改用 [ground] mode = fixed_height / actor / trace / off")
    sa = _get(S, "render.shutter_angle")
    if sa is not None and (isinstance(sa, bool) or not isinstance(sa, (int, float)) or not 0 <= sa <= 360):
        r.error(f"Style render.shutter_angle = {sa!r} 必须是 0～360 的数（Motion Blur Amount = 角度 / 360）")
    cams = _get(P, "actors.cameras")
    if cams is not None and not isinstance(cams, list):
        r.error("actors.cameras 必须是列表")
    for i, c in enumerate(_get(P, "camera.calibration") or []):
        ok = isinstance(c, list) and len(c) == 2 and isinstance(c[0], int) and isinstance(c[1], list) and len(c[1]) == 3
        if not ok:
            r.error(f"camera.calibration[{i}] 格式应为 [帧号, [x, y, z]]")
    # 角色导入检查选项（可选）
    from ..charcheck import options as _char_options
    for msg in _char_options(P.get("character_import"))[1]:
        r.error(msg)
    # 时间轴：只支持整数帧率；区间半开（见 timeline.py）
    from ..timeline import check_fps, check_frame_range
    fps = _get(P, "timing.fps")
    if fps is not None:
        msg = check_fps(fps)
        if msg: r.error(msg)
    fr = _get(P, "timing.frame_range")
    if fr is not None:
        msg = check_frame_range(fr)
        if msg: r.error(msg)
    ao = _get(P, "timing.audio_offset_frames")
    if ao is not None and (isinstance(ao, bool) or not isinstance(ao, int)):
        r.error(f"timing.audio_offset_frames = {ao!r} 必须是整数帧（序列帧率下）")
    vf = _get(P, "camera.vmd_fps")
    if vf is not None and (isinstance(vf, bool) or not isinstance(vf, (int, float)) or vf <= 0):
        r.error(f"camera.vmd_fps = {vf!r} 必须是正数（MMD 默认 30）")
    ax = _get(P, "camera.axis") or {}
    if ax and (ax.get("ix", 0) not in (0, 2) or ax.get("iy", 2) not in (0, 2) or ax.get("ix", 0) == ax.get("iy", 2)):
        r.error("camera.axis：ix / iy 只能是 0 或 2 且不能相同")
    # 模型（材质模型）
    models = S.get("models", {})
    if not models:
        r.error("Style 里没有任何 [models.*]：至少定义一个材质模型")
    for name, m in models.items():
        if m.get("master") not in MODEL_MASTERS:
            r.error(f"models.{name}.master = {m.get('master')!r} 不合法（可选 {sorted(MODEL_MASTERS)}）")
        if m.get("blend", "pmx_auto") not in MODEL_BLENDS:
            r.error(f"models.{name}.blend = {m.get('blend')!r} 不合法")
        tp = m.get("toon")
        if m.get("master") == "toon" and not tp:
            r.error(f"models.{name} 是 toon 但没有 [models.{name}.toon]（diffuse_ramp 等）")
        if tp:
            for rk in ("diffuse_ramp", "specular_ramp"):
                rn = tp.get(rk)
                if rn and rn != "pmx" and rn not in S.get("ramps", {}):
                    r.error(f"models.{name}.toon.{rk} = {rn!r} 在 [ramps] 里没有定义")
    # UE 5.8 扩展（排线、清漆、按镜头换灯、调色……）
    from ..ue58 import check_style
    errs58, need58 = check_style(S)
    for msg in errs58:
        r.error(msg)
    if need58:
        r.info(f"需要 Substrate 的 Adaptive GBuffer：{need58}（Blendable 工程里 materials 步骤会报错）")
    # 分类规则
    rules = _get(S, "classify.rules") or []
    fallback = _get(S, "classify.fallback")
    if not fallback:
        r.warn("classify.fallback 没设：没被任何规则匹配到的材质会报错")
    elif fallback not in models:
        r.error(f"classify.fallback = {fallback!r} 不是已定义的模型")
    for i, rule in enumerate(rules):
        if "model" in rule and rule["model"] not in models:
            r.error(f"classify.rules[{i}].model = {rule['model']!r} 未定义")
        if not rule.get("match"):
            r.error(f"classify.rules[{i}] 没有 match 条件")
    for i, ov in enumerate(P.get("material_overrides", []) + S.get("material_overrides", [])):
        if not ov.get("match"):
            r.error(f"material_overrides[{i}] 没有 match 条件")
        if "model" in ov.get("set", {}) and ov["set"]["model"] not in models:
            r.error(f"material_overrides[{i}].set.model = {ov['set']['model']!r} 未定义")
    # 灯光
    lt = S.get("lighting", {})
    if lt.get("rig") == "lights":
        if not lt.get("lights"):
            r.error("lighting.rig = 'lights' 但没有 [[lighting.lights]]")
        labels = set()
        for i, L in enumerate(lt.get("lights", [])):
            if not L.get("label"):
                r.error(f"lighting.lights[{i}] 缺少 label")
            if L.get("label") in labels:
                r.error(f"灯光 label 重复：{L.get('label')}")
            labels.add(L.get("label"))
            if L.get("follow", "world") not in LIGHT_FOLLOW:
                r.error(f"lighting.lights[{i}].follow 不合法")
            if L.get("follow") == "camera" and not cams:
                r.error(f"灯 {L.get('label')} 跟随相机，但项目没有 actors.cameras")
    # 物理烘焙、按镜头换人换景、粒子
    from ..particles import check as check_particles
    from ..physics import check as check_physics
    from ..switching import check as check_switch
    cuts = _get(P, "camera.cuts")
    if cuts is not None and (not isinstance(cuts, list) or any(isinstance(c, bool) or not isinstance(c, int) for c in cuts) or cuts != sorted(set(cuts))):
        r.error("camera.cuts 必须是递增的整数帧列表"); cuts = None
    cuts = set(cuts) if cuts else None
    for errs, warns in (check_physics(P.get("physics"), fr, cuts), check_switch(P.get("switch"), fr, cuts), check_particles(P.get("particles"), fr, cuts)):
        for msg in errs: r.error(msg)
        for msg in warns: r.warn(msg)
    # 渲染
    rd = S.get("render", {})
    of = rd.get("output_fps")
    if of is not None:
        msg = check_fps(of)
        if msg: r.error(msg.replace("timing.fps", "render.output_fps"))
        elif isinstance(fps, int) and fps and of % fps: r.warn(f"render.output_fps = {of} 不是 timing.fps = {fps} 的整数倍：每帧停留时间不一样，画面会抖")
    ts, sp = rd.get("temporal_samples", 1), rd.get("spatial_samples", 1)
    if rd.get("aa") == "taa" and ts * sp > 8:
        r.warn("TAA + 总采样 > 8：官方建议改成 aa = 'none'，或同时提高 r.TemporalAASamples（见 research.md §6）")
    if rd.get("format") in ("png", "jpg", "bmp") and rd.get("extra_passes"):
        r.warn("额外后期材质通道：官方文档要求输出 EXR（实测 PNG 也能出 8bit 遮罩），按需要改格式")
    return r
