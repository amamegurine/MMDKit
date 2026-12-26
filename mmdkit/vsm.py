# mmdkit/vsm.py — VSM「一次通过投影最大灯光溢出」诊断（纯 Python）。只诊断，不修改任何场景参数或 cvar。
#   官方 VSM 文档没有解释 r.Shadow.Virtual.OnePassProjection.MaxLightsPerPixel 的默认值与后果（未找到），
#   所以阈值是启发式的（可配置 diagnostics.vsm_overlap_warn），只用来排序和提示。
import math


def overlapping_lights(lights, points):
    """lights: [dict(label, type, pos=(x,y,z), radius, cast_shadows)]（只传局部光）；points: [(x,y,z)] 角色/相机的关注点。
    返回 (每个点的重叠灯数最大值, 按「影响了多少个关注点」降序排列的 [(灯, 命中点数)])"""
    shadow = [l for l in lights if l.get("cast_shadows")]
    per_light = []
    per_point = [0] * len(points)
    for l in shadow:
        hit = 0
        for i, p in enumerate(points):
            if math.dist(l["pos"], p) <= float(l["radius"]):
                hit += 1; per_point[i] += 1
        if hit:
            per_light.append((l, hit))
    per_light.sort(key=lambda t: (-t[1], t[0]["label"]))
    return (max(per_point) if per_point else 0), per_light


def report_overlap(lights, points, warn_at, report, top=8):
    mx, ranked = overlapping_lights(lights, points)
    if not ranked:
        report.info(f"VSM 诊断：关注点范围内没有投射阴影的局部光（共检查 {len(lights)} 盏局部光）")
        return mx
    names = "；".join(f"{l['label']}({l['type']}, 半径 {l['radius']:.0f} cm, 覆盖 {n}/{len(points)} 个关注点)" for l, n in ranked[:top])
    msg = f"VSM 诊断：关注点处最多有 {mx} 盏投射阴影的局部光重叠；前 {min(top, len(ranked))} 盏：{names}"
    if mx >= warn_at:
        report.warn(msg + "。若日志出现「[VSM]一次通过投影最大灯光溢出」，可选：关掉其中一部分的阴影、缩小衰减半径、"
                          "改用 MegaLights；本工具不会自动改场景（阈值是启发式的，以 VSM 可视化目检为准）")
    else:
        report.info(msg)
    return mx
