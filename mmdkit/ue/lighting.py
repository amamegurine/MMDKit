# mmdkit/ue/lighting.py — 按 Style Profile [lighting] 布光
#   rig = "scene_only"：不建灯，只设置角色的光照通道
#   rig = "lights"：按 [[lighting.lights]] 建灯；每盏灯 follow = "world"（固定方向/位置）或 "camera"
#     （水平朝向逐帧跟随当前镜头 + 偏移；切镜帧常量插值，不在两镜头之间扫过去）
#   shot_overrides：{ "镜头起始帧" = { yaw, pitch, lights = ["灯的标签"] } } 单个镜头换角度；不写 lights 时所有跟随镜头的灯都换成这个角度
#   UE 5.8 扩展（每盏灯自己写，默认都没有）：
#     shots = [{ start = 帧, blend = 过渡帧数, color = [r,g,b], intensity = 数 }]   按镜头换颜色和强度
#     pulse = { start, period, amount, decay, every, from, to }                    跟拍子变亮（见 shotkeys.py）
#     light_function = { pattern, tile, angle, spin, strength, fade_distance }      灯光图案
#     megalights_shadow = "raytracing" | "vsm" | "default"、diffuse_scale、volumetric_scattering
#   key_direction_mpc：把某盏灯（默认第一盏 follow=camera 的）方向逐帧写进 MPC（材质边缘光用）
# 镜头信息读 Camera Cuts（sequence.py）。
import math

import unreal

from ..ledger import Ledger
from .. import shotkeys
from .base import EAS, EAL, find_actor, bindings_for_actor, load_managed_world_partition_actors, ensure_writable, save_current_level, set_prop, save, ticks_per_frame
from .lifecycle import _children, reuse_or_spawn, ensure_binding, replace_tracks, destroy_managed_actor, remove_binding, refresh_sequencer
from .sequence import camera_bindings, per_frame_camera
from .materials import mpc_path
from . import matplus

LIN = unreal.MovieSceneKeyInterpolation.LINEAR
CON = unreal.MovieSceneKeyInterpolation.CONSTANT
FOLDER = "MMDKit/Lights"
TYPES = {"directional": unreal.DirectionalLight, "point": unreal.PointLight, "spot": unreal.SpotLight, "rect": unreal.RectLight}


def _channels(ch):
    lc = unreal.LightingChannels()
    for i in range(3):
        lc.set_editor_property(f"channel{i}", i in ch)
    return lc


def _unwrap(prev, v):
    if prev is None: return v
    while v - prev > 180: v -= 360
    while v - prev < -180: v += 360
    return v


def _configure_light(a, L, report):
    """把风格里的灯参数写到（新建或复用的）灯上；幂等"""
    cls = TYPES[L.get("type", "directional")]
    a.set_folder_path(FOLDER)
    a.set_actor_location(unreal.Vector(*L.get("location", [0.0, 0.0, 400.0])), False, False)
    a.set_actor_rotation(unreal.Rotator(0.0, float(L.get("pitch", -45.0)), float(L.get("yaw", 0.0))), False)
    c = a.light_component
    set_prop(c, "mobility", unreal.ComponentMobility.MOVABLE, report)
    if "units" in L and cls is not unreal.DirectionalLight:           # 先定单位再写强度，否则数值会被换算
        set_prop(c, "intensity_units", {"candela": unreal.LightUnits.CANDELAS, "lumen": unreal.LightUnits.LUMENS, "unitless": unreal.LightUnits.UNITLESS}[L["units"]], report)
    set_prop(c, "intensity", float(L.get("intensity", 1.0)), report)
    if L.get("temperature"):
        set_prop(c, "use_temperature", True, report); set_prop(c, "temperature", float(L["temperature"]), report)
        c.set_light_color(unreal.LinearColor(1, 1, 1, 1))
    else:
        set_prop(c, "use_temperature", False, report); c.set_light_color(unreal.LinearColor(*(L.get("color", [1, 1, 1]) + [1])[:4]))
    set_prop(c, "lighting_channels", _channels(L.get("channels", [0])), report)
    set_prop(c, "cast_shadows", bool(L.get("cast_shadows", True)), report)
    for key, prop in (("indirect_intensity", "indirect_lighting_intensity"), ("specular_scale", "specular_scale"),
                      ("transmission", "transmission"), ("diffuse_scale", "diffuse_scale"), ("volumetric_scattering", "volumetric_scattering_intensity")):
        if key in L: set_prop(c, prop, L[key], report)
    if cls is unreal.DirectionalLight:
        set_prop(c, "atmosphere_sun_light", bool(L.get("atmosphere_sun", False)), report)
        if "cinematic_shadows_only" in L: set_prop(c, "cast_shadows_from_cinematic_objects_only", bool(L["cinematic_shadows_only"]), report)
        if "source_angle" in L: set_prop(c, "light_source_angle", float(L["source_angle"]), report)
        if "forward_shading_priority" in L: set_prop(c, "forward_shading_priority", int(L["forward_shading_priority"]), report)
    if cls is unreal.RectLight and "size" in L:                       # [宽, 高] 厘米；大块面光 = 柔光板，给皮革和金属反光用
        set_prop(c, "source_width", float(L["size"][0]), report); set_prop(c, "source_height", float(L["size"][1]), report)
    if cls is not unreal.DirectionalLight and "attenuation_radius" in L: set_prop(c, "attenuation_radius", float(L["attenuation_radius"]), report)
    if "megalights" in L:
        set_prop(c, "allow_mega_lights", bool(L["megalights"]), report)
    if "megalights_shadow" in L:
        E = unreal.MegaLightsShadowMethod
        set_prop(c, "mega_lights_shadow_method", {"default": E.DEFAULT, "raytracing": E.RAY_TRACING, "vsm": E.VIRTUAL_SHADOW_MAP}[L["megalights_shadow"]], report)
    return a


def _light_function(cfg, a, L, report):
    lf, c = L.get("light_function"), a.light_component
    if lf is None:
        if c.get_editor_property("light_function_material") is not None: c.set_light_function_material(None)
        return
    mi = matplus.light_function(cfg, L["label"], lf, report)
    if mi is None: report.error(f"灯 {L['label']}：灯光图案没有建成"); return
    c.set_light_function_material(mi)
    if "size" in lf: c.set_light_function_scale(unreal.Vector(float(lf["size"]), float(lf["size"]), 1024.0))     # 平行光：一个图案覆盖多少厘米
    if "fade_distance" in lf: c.set_light_function_fade_distance(float(lf["fade_distance"]))


def _is_prop(cls, names):
    return lambda t: isinstance(t, cls) and str(t.get_property_name()) in names


def _shot_tracks(Lg, seq, a, L, fr, report):
    """把 shots / pulse 写成灯组件的 Intensity、LightColor 轨道；都没写时清掉以前留下的轨道"""
    c, label = a.light_component, L["label"]
    sh, pulse = L.get("shots") or [], L.get("pulse")
    want_i = bool(pulse) or any("intensity" in s for s in sh); want_c = any("color" in s for s in sh)
    owner = bindings_for_actor(seq, a)
    if not (want_i or want_c) and not owner: return
    b = ensure_binding(Lg, seq, a, report, f"灯 {label}")
    if b is None: return
    if not (want_i or want_c) and not _children(seq, b): return
    cb = ensure_binding(Lg, seq, c, report, f"灯 {label} 组件", parent=b)
    if cb is None: return
    ip = lambda k: LIN if k == "linear" else CON
    for on, cls, prop, names, vals in ((want_i, unreal.MovieSceneFloatTrack, "Intensity", ("Intensity",), lambda: [shotkeys.with_pulse(shotkeys.steps(sh, "intensity", L.get("intensity", 1.0), fr), pulse, fr)]),
                                       (want_c, unreal.MovieSceneColorTrack, "LightColor", ("LightColor",), lambda: shotkeys.steps(sh, "color", L.get("color", [1, 1, 1]), fr))):
        if not on:
            for t in [t for t in cb.get_tracks() if _is_prop(cls, names)(t)]: Lg.on_commit(f"删除灯 {label} 旧的 {prop} 轨道", lambda t=t: cb.remove_track(t))
            continue
        t = replace_tracks(Lg, cb, _is_prop(cls, names), lambda: cb.add_track(cls), f"灯 {label} {prop}")
        t.set_property_name_and_path(prop, prop); s = t.add_section(); s.set_range(fr[0], fr[1]); ch = s.get_all_channels(); v = vals()
        if prop == "Intensity":
            for f, x, k in v[0]: ch[0].add_key(unreal.FrameNumber(f), x, interpolation=ip(k))
            report.info(f"灯 {label}：强度 {len(v[0])} 个关键帧")
        else:
            for f, x, k in v:
                for i in range(3): ch[i].add_key(unreal.FrameNumber(f), x[i], interpolation=ip(k))
            ch[3].add_key(unreal.FrameNumber(fr[0]), 1.0, interpolation=CON); report.info(f"灯 {label}：颜色 {len(v)} 个关键帧")


def plan(cfg, report):
    """只读计划（Dry Run 也完整执行）：角色、序列、灯光类型、要删除的旧灯、跟随镜头所需的 Camera Cuts 与相机关键帧、MPC"""
    S = cfg.style.get("lighting", {})
    rig = S.get("rig")
    load_managed_world_partition_actors(cfg, report)
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor)
    lights = S.get("lights", []) if rig == "lights" else []
    report.info(f"布光：{rig}，{len(lights)} 盏灯：" + "，".join(f"{L['label']}({L.get('type', 'directional')}, {L.get('follow', 'world')})" for L in lights))
    for L in lights:
        if TYPES.get(L.get("type", "directional")) is None:
            report.error(f"灯 {L['label']}：未知类型 {L.get('type')}（可选 {sorted(TYPES)}）")
    seq = unreal.load_asset(cfg.require("ue.sequence"))
    if not isinstance(seq, unreal.LevelSequence):
        report.error(f"找不到序列 {cfg.get('ue.sequence')}（先跑 camera）"); seq = None
    labels = {L["label"] for L in lights}
    existing, stale = {}, []
    by_label = {}
    for a in EAS.get_all_level_actors():
        if a.get_actor_label() in labels:
            by_label.setdefault(a.get_actor_label(), []).append(a)
        elif isinstance(a, unreal.Light) and str(a.get_folder_path()).startswith(FOLDER):
            stale.append(a)                       # 受管文件夹里、已不在风格配置中的灯：全部成功后再删
    for L in lights:
        hits, want = by_label.get(L["label"], []), TYPES.get(L.get("type", "directional"))
        bad = [a for a in hits if want is None or type(a) is not want]
        if bad:
            report.error(f"场景里已有同名但类型不是 {want.__name__ if want else L.get('type')} 的对象 {L['label']}（{type(bad[0]).__name__}），改名或删除后再运行（不会自动删除）")
        elif len(hits) > 1:
            report.error(f"灯 {L['label']}：场景里有 {len(hits)} 个同名灯（不会自动删除）")
        elif hits:
            existing[L["label"]] = hits[0]
            if seq is not None and len(bindings_for_actor(seq, hits[0])) > 1:
                report.error(f"灯 {L['label']}：序列里有多个绑定，请先清理（不会自动删除）")
    fr = cfg.require("timing.frame_range")
    follow = [L for L in lights if L.get("follow") == "camera"]
    cam_info = None
    if follow and seq is not None:
        cams = camera_bindings(cfg, seq, report)
        cam_info = per_frame_camera(seq, cams, report, fr, cfg.get("camera.cuts"))
        if not cam_info[1]:
            report.error("跟随镜头的灯需要相机逐帧关键帧，但一帧都没读到（先跑 camera）")
    mpc_cfg = S.get("key_direction_mpc")
    mpc = None
    if mpc_cfg and follow:
        mpc = unreal.load_asset(mpc_path(cfg)) if EAL.does_asset_exist(mpc_path(cfg)) else None
        if mpc is None:
            report.error(f"key_direction_mpc 需要 {mpc_path(cfg)}（先跑 materials）")
    if char is not None:
        report.plan(f"角色光照通道 → {S.get('character_channels', [0])}")
    if stale:
        report.plan(f"全部成功后删除不再使用的受管灯 {len(stale)} 盏：{[a.get_actor_label() for a in stale[:6]]}")
    for L in lights:
        report.plan(f"{'原地更新' if L['label'] in existing else '新建'}灯 {L['label']}（{L.get('type', 'directional')}，{L.get('follow', 'world')}"
                    + (f"，{len(cam_info[1])} 帧跟随镜头" if L.get("follow") == "camera" and cam_info else "") + "）")
    if mpc is not None:
        report.plan(f"主光方向逐帧写入 {mpc.get_name()}.{mpc_cfg.get('parameter', 'KeyDir')}")
    return dict(S=S, char=char, seq=seq, lights=lights, labels=labels, existing=existing,
                stale_labels=[a.get_actor_label() for a in stale], fr=fr, follow=follow,
                cam_info=cam_info, mpc_cfg=mpc_cfg, mpc=mpc)


def apply(cfg, p, report):
    ensure_writable(cfg, report)
    S, char, seq, lights, labels, fr, follow = (p[k] for k in ("S", "char", "seq", "lights", "labels", "fr", "follow"))
    smc = char.skeletal_mesh_component
    owner, pose, starts, ends = p["cam_info"] or (None, {}, set(), set())
    key_dir = {}
    mpc_cfg = p["mpc_cfg"]
    key_label = (mpc_cfg or {}).get("light") or (follow[0]["label"] if follow else None)
    overrides = {int(k): v for k, v in (S.get("shot_overrides") or {}).items()}
    with Ledger(report, "布光") as Lg:
        report.action("设置角色光照通道")
        set_prop(smc, "lighting_channels", _channels(S.get("character_channels", [0])), report)
        if "character_cast_cinematic_shadow" in S:
            set_prop(smc, "cast_cinematic_shadow", bool(S["character_cast_cinematic_shadow"]), report)
        for L in lights:
            cls = TYPES[L.get("type", "directional")]
            loc = L.get("location", [0.0, 0.0, 400.0])
            a, _new = reuse_or_spawn(Lg, seq, p["existing"].get(L["label"]),
                                     lambda cls=cls, loc=loc: EAS.spawn_actor_from_class(cls, unreal.Vector(*loc), unreal.Rotator(0, 0, 0)),
                                     L["label"], "灯", report, FOLDER)
            _configure_light(a, L, report)
            _light_function(cfg, a, L, report)
            animated = bool(L.get("shots") or L.get("pulse"))
            if L.get("follow") != "camera" and animated:
                _shot_tracks(Lg, seq, a, L, fr, report); continue
            if L.get("follow") != "camera":
                for b in bindings_for_actor(seq, a):          # 以前跟随镜头、现在改成世界空间：成功后移除它的绑定
                    Lg.on_commit(f"移除灯 {L['label']} 的旧绑定", lambda b=b: remove_binding(seq, b, report))
                continue
            b = ensure_binding(Lg, seq, a, report, f"灯 {L['label']}")
            if b is None:
                report.raise_if_errors("布光（绑定）")
            tr = replace_tracks(Lg, b, lambda t: isinstance(t, unreal.MovieScene3DTransformTrack),
                                lambda: b.add_track(unreal.MovieScene3DTransformTrack), f"灯 {L['label']} 变换")
            sec = tr.add_section(); sec.set_range(fr[0], fr[1])
            ch = sec.get_all_channels()
            for c_, v in zip(ch, loc + [0.0, float(L.get("pitch", -45.0)), 0.0, 1.0, 1.0, 1.0]): c_.set_default(float(v))
            prev = prev_pitch = None
            shot_start = None
            for f in range(fr[0], fr[1]):
                if f not in pose:
                    continue
                if f in starts or shot_start is None: shot_start = f
                yo, po = float(L.get("yaw", 0.0)), float(L.get("pitch", -45.0))
                if shot_start in overrides and L["label"] in (overrides[shot_start].get("lights") or [L["label"]]):
                    yo, po = float(overrides[shot_start].get("yaw", yo)), float(overrides[shot_start].get("pitch", po))
                y = pose[f][5] + yo
                y = y if f in starts else _unwrap(prev, y); prev = y
                ip = CON if f in ends else LIN
                ch[5].add_key(unreal.FrameNumber(f), y, interpolation=ip)
                if po != prev_pitch:
                    ch[4].add_key(unreal.FrameNumber(f), po, interpolation=CON); prev_pitch = po
                if L["label"] == key_label:
                    key_dir[f] = (y, po, ip)
            report.info(f"{L['label']}：{len(pose)} 帧跟随镜头")
            _shot_tracks(Lg, seq, a, L, fr, report)
        for a in [x for x in EAS.get_all_level_actors() if isinstance(x, unreal.Light) and x.get_actor_label() in p.get("stale_labels", [])]:
            Lg.on_commit(f"删除不再使用的灯 {a.get_actor_label()}", lambda a=a: destroy_managed_actor(seq, a, report, "灯"))
        a = None
        report.raise_if_errors("布光（执行）")
    refresh_sequencer()
    mpc = p["mpc"]
    if mpc is not None and key_dir:
        tr = next((t for t in seq.get_tracks() if isinstance(t, unreal.MovieSceneMaterialParameterCollectionTrack) and t.get_editor_property("mpc") == mpc), None)
        if tr is None:
            tr = seq.add_track(unreal.MovieSceneMaterialParameterCollectionTrack); tr.set_editor_property("mpc", mpc)
        ms = tr.get_sections()[0] if tr.get_sections() else tr.add_section()
        ms.set_range(fr[0], fr[1])
        pname = mpc_cfg.get("parameter", "KeyDir")
        ms.remove_color_parameter(pname)
        tpf = ticks_per_frame(seq)                # 参数段的关键帧时间单位是 tick
        for f in sorted(key_dir):
            y, p_, ip = key_dir[f]
            yr, pr_ = math.radians(y), math.radians(p_)
            fwd = (math.cos(pr_) * math.cos(yr), math.cos(pr_) * math.sin(yr), math.sin(pr_))
            ms.add_color_parameter_key(pname, unreal.FrameNumber(int(round(f * tpf))), unreal.LinearColor(-fwd[0], -fwd[1], -fwd[2], 0.0), ip)
        report.info(f"{key_label} 方向 {len(key_dir)} 帧 → {mpc.get_name()}.{pname}")
    # 体检：其他灯是否照到角色
    ch_set = set(S.get("character_channels", [0]))
    hits = []
    for a in EAS.get_all_level_actors():
        if isinstance(a, unreal.Light) and a.get_actor_label() not in labels:
            try:
                lc = a.light_component.get_editor_property("lighting_channels")
                hit = [i for i in range(3) if lc.get_editor_property(f"channel{i}") and i in ch_set]
            except Exception:
                hit = []
            if hit and not a.is_hidden_ed():
                hits.append(f"{a.get_actor_label()}{hit}")
    if hits:
        if S.get("scene_lights_on_character", "warn") == "warn":
            report.error_many("场景灯也在角色的光照通道上，会照到角色", hits, level="warn")
        else:
            report.info(f"场景灯也在角色通道上（按风格设置允许）：{hits[:6]}")
    report.action("保存序列"); report.touch(seq)
    EAL.save_loaded_asset(seq)
    save_current_level(report)


def run(cfg, report, dry_run):
    p = plan(cfg, report)
    report.raise_if_errors("灯光（计划）")
    if dry_run:
        return
    apply(cfg, p, report)
