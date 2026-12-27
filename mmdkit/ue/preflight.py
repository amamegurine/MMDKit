# mmdkit/ue/preflight.py — 出片前体检（只读；严重问题 → 错误 → 抛 FlowError，让后续步骤停下）
#   分两段（stage）：
#     pre   —— 排队前：启动参数、序列、角色、镜头、灯、后期、材质、音频。不依赖渲染队列
#     queue —— 排队后：队列里勾选的任务与 [render] 设置逐项对照
#     all   —— 两段都做（单独运行 preflight 的默认值；队列还没排时 queue 段会报错，这是预期）
#   go = pre → render 排队 → queue，任何一段失败都不会开始渲染（工具从不启动渲染）
#   体检要排在排队之前：排在之后的话，发现问题也阻止不了队列。做法：
#   - 只读，不保存（save_dirty = True 才保存）
#   - 检查项全部来自项目配置/风格配置，不写死帧数、切点、名字
#   - 失败时抛异常；一条命令脚本应「先体检、后排队」
import unreal

from ..vmd import read_camera, scaled_shots
from ..pmx.inventory import build_inventory
from ..style.resolve import resolve_all
from .base import EAS, EAL, MEL, find_actor, find_binding, load_managed_world_partition_actors, cvar_int, safe_name, save_project_dirty, ticks_per_frame
from ..timeline import audio_section
from ..vsm import report_overlap
from ..shader_log import report_log
from ..render_cfg import motion_blur_amount, TEXTURE_STREAMING
from ..material_usage import needed_usages, check_usages
from .sequence import camera_bindings, shots


def run(cfg, report, stage="all", save=False, expect_jobs=None):
    if stage not in ("pre", "queue", "all"):
        report.error(f"未知体检阶段 {stage}（pre / queue / all）"); report.raise_if_errors("体检"); return
    if stage in ("pre", "all"):
        check_pre(cfg, report)
    if stage in ("queue", "all"):
        check_queue(cfg, report, expect_jobs)
    if save:
        save_project_dirty(cfg, report)
    report.raise_if_errors(f"体检（{stage}）")


def check_audio(cfg, seq, report):
    audio = cfg.get("paths.audio")
    tracks = [t for t in seq.get_tracks() if isinstance(t, unreal.MovieSceneAudioTrack)]
    if not audio:
        return
    secs = [s for t in tracks for s in t.get_sections()]
    if len(secs) != 1:
        report.error(f"音频段 {len(secs)} 个（应为 1，先跑 camera）"); return
    sec = secs[0]
    snd = sec.get_sound()
    if snd is None:
        report.error("音频段没有声音资产"); return
    dur = None
    try: dur = float(snd.get_editor_property("duration"))
    except Exception: pass
    fr = cfg.require("timing.frame_range")
    want = audio_section(cfg.get("timing.audio_offset_frames", 0) or 0, dur, cfg.require("timing.fps"), fr)
    have = (sec.get_start_frame(), sec.get_end_frame())
    try: off = sec.get_start_offset().value / ticks_per_frame(seq)
    except Exception: off = None
    ok = want and have == (want[0], want[1]) and (off is None or abs(off - want[2]) < 0.5)
    (report.info if ok else report.error)(f"音频段 [{have[0]}, {have[1]})，文件内起点 {off} 帧（配置要求 {want}）")


def check_audio_sync(cfg, report):
    """编辑器预览卡顿时，引擎按错误的时钟判断「音画不同步」而重放音乐，于是越播越对不上（2026-12 实测）。只影响预览，不影响出片"""
    if not cfg.get("paths.audio"): return
    v = cvar_int("Sequencer.Audio.UseAudioClockForAudioDesync")
    if v is None or v >= 1: report.info("预览音频同步：按音频时钟判断" if v else "预览音频同步：读不到控制台变量，跳过"); return
    report.warn("编辑器预览卡顿后音乐可能和画面错开：在工程的 Config/DefaultEngine.ini 的 [SystemSettings] 加 "
                "Sequencer.Audio.UseAudioClockForAudioDesync=1 和 Sequencer.Audio.MaxDesyncTolerance=0.1，再重启编辑器")


def check_physics(cfg, report):
    """[physics]：出片前应当是烘焙好的固定动画（实时物理的结果随帧率变化，出片和预览会不一样）"""
    if not cfg.get("physics"): return
    from . import physics
    seq, items = physics._open(cfg, report); main = cfg.get("physics").get("main_take", "main")
    for a, actor, track in items:
        s, n = physics._state(actor, track, physics.P.baked_assets(a, main), a["animation"].split(".")[0])
        if s == "baked": report.info(f"{a['label']}：物理已烘焙（{n} 段）")
        else: report.warn(f"{a['label']}：物理是{'实时计算' if s == 'live' else '混合状态'}，出片结果会随帧率变化；建议先 record → bake")


def check_cut_keys(cfg, seq, report):
    from . import cutkeys
    try: cutkeys.check(cfg, seq, report)
    except Exception as e: report.warn(f"没能检查切镜处的关键帧：{type(e).__name__}: {e}")


def check_orphan_bindings(seq, report):
    """只读：找出「组件类绑定却没有有效父绑定」的孤儿子绑定（例如删相机后留下的 CameraComponent）。
    UE 5.8.3 实测（2026-10-18）：MRQ 新建任务时对每个镜头 × 每个孤儿报
    「A camera binding was found ... invalid parent ... skipping」（6 个孤儿 × 142 镜头 = 852 行 Error），然后跳过。
    只报警告，不删除（删除绑定属于写操作）"""
    orphans, unknown = [], 0
    for b in seq.get_bindings():
        try:
            p = b.get_parent()
            if p and p.is_valid():
                continue
            cls = b.get_possessed_object_class() if hasattr(b, "get_possessed_object_class") else None
        except Exception:
            unknown += 1; continue
        if cls is None:
            continue
        try:      # cls 是 unreal.Class 实例：用 Kismet 的 class_is_child_of；不可用时退回按类名判断
            is_comp = bool(unreal.MathLibrary.class_is_child_of(cls, unreal.ActorComponent.static_class()))
        except Exception:
            try: is_comp = "Component" in str(cls.get_name())
            except Exception: is_comp = False
        if is_comp:
            try: gid = b.get_id().to_string()
            except Exception: gid = "?"
            orphans.append(f"{b.get_display_name()}({gid})")
    if orphans:
        report.warn(f"序列里有 {len(orphans)} 个孤儿组件绑定（父绑定已不存在）：{orphans[:8]}。MRQ 会跳过它们但每个镜头都报 Error；"
                    "本工具不自动删除")
    else:
        report.info("序列里没有孤儿组件绑定")
    if unknown:
        report.warn(f"有 {unknown} 个绑定读不到父绑定/类型，没检查")


def check_vsm(cfg, char, report):
    """VSM 灯光溢出诊断（只读）：列出投射阴影的局部光与它们覆盖角色/相机关注点的情况，不改任何参数"""
    lights = []
    for a in EAS.get_all_level_actors():
        if isinstance(a, (unreal.PointLight, unreal.SpotLight, unreal.RectLight)):
            c = a.get_component_by_class(unreal.LocalLightComponent)
            if c is None:
                continue
            p = a.get_actor_location()
            try:
                radius = float(c.get_editor_property("attenuation_radius"))
                cast = bool(c.get_editor_property("cast_shadows"))
            except Exception:
                continue
            lights.append(dict(label=a.get_actor_label(), type=type(a).__name__, pos=(p.x, p.y, p.z), radius=radius, cast_shadows=cast))
    points = []
    if char is not None:
        p = char.get_actor_location(); points.append((p.x, p.y, p.z))
    for label in cfg.get("actors.cameras", []) or []:
        for a in EAS.get_all_level_actors():
            if a.get_actor_label() == label:
                p = a.get_actor_location(); points.append((p.x, p.y, p.z))
    if not points:
        report.info("VSM 诊断：没有关注点（角色/相机未找到），跳过"); return
    report_overlap(lights, points, int(cfg.get("diagnostics.vsm_overlap_warn", 8)), report)


def check_log(report):
    """读当前编辑器日志，按 PSO / 着色器行分类（首次预览提示 / 可恢复回退 / 真正失败）。读不到就跳过"""
    try:
        d = unreal.Paths.project_log_dir()
        import glob, os
        files = sorted(glob.glob(os.path.join(d, "*.log")), key=os.path.getmtime)
        if not files:
            return
        with open(files[-1], encoding="utf-8", errors="replace") as fh:
            report_log(fh.read().splitlines(), report)
    except Exception as e:
        report.warn(f"读不到编辑器日志，跳过 PSO / 着色器分类：{type(e).__name__}: {e}")


def check_motion_blur(cfg, report):
    """每台相机的 Motion Blur Amount 应等于 shutter_angle / 360（render 步骤写入）"""
    R = cfg.style.get("render", {})
    if "shutter_angle" not in R:
        return
    want = motion_blur_amount(R["shutter_angle"])
    for label in cfg.get("actors.cameras", []) or []:
        for a in EAS.get_all_level_actors():
            if a.get_actor_label() == label and isinstance(a, unreal.CineCameraActor):
                pp = a.get_cine_camera_component().get_editor_property("post_process_settings")
                got = pp.get_editor_property("motion_blur_amount"); ov = pp.get_editor_property("override_motion_blur_amount")
                ok = ov and abs(got - want) < 1e-4
                (report.info if ok else report.warn)(f"相机 {label} 动态模糊量 {got:.4f}（override={ov}，快门 {R['shutter_angle']}° 应为 {want:.4f}）"
                                                     + ("" if ok else "：先跑 render"))


def check_pre(cfg, report):
    S, P = cfg.style, cfg.project
    try:
        cl = unreal.SystemLibrary.get_command_line()
        for flag in cfg.get("ue.startup_flags", []) or []:
            (report.info if flag.lower() in cl.lower() else report.error)(f"启动参数 {flag}：{'有' if flag.lower() in cl.lower() else '缺少'}")
    except Exception:
        report.warn("读不到启动参数")
    load_managed_world_partition_actors(cfg, report)
    seq = unreal.load_asset(cfg.require("ue.sequence"))
    if seq is None:
        report.error(f"找不到序列 {cfg.get('ue.sequence')}"); report.raise_if_errors("体检"); return
    fr = cfg.require("timing.frame_range"); fps = cfg.require("timing.fps")
    rate = seq.get_display_rate()
    (report.info if (rate.numerator, rate.denominator) == (fps, 1) else report.error)(f"序列帧率 {rate.numerator}/{rate.denominator}（配置 {fps}）")
    rng = (seq.get_playback_start(), seq.get_playback_end())
    (report.info if list(rng) == list(fr) else report.error)(f"播放范围 {rng}（配置 {fr}）")
    char = find_actor(cfg.require("actors.character"), report, "角色", unreal.SkeletalMeshActor)
    if char:
        b = find_binding(seq, char, report, "角色")
        if b and not any(isinstance(t, unreal.MovieSceneSkeletalAnimationTrack) for t in b.get_tracks()):
            report.error("角色绑定上没有动画轨")
        smc = char.skeletal_mesh_component
        post = S.get("post", {})
        if (post.get("rim", {}).get("enabled") or post.get("matte", {}).get("enabled")) and not smc.get_editor_property("render_custom_depth"):
            report.error("角色没开 Render Custom Depth（边缘光/遮罩会失效）")
        if post.get("contact_shadow", {}).get("enabled") and smc.get_editor_property("receives_decals"):
            report.error("角色会接收贴花（接地影会把鞋子染黑）")
        lc = smc.get_editor_property("lighting_channels")
        want = set(S.get("lighting", {}).get("character_channels", [0]))
        got = {i for i in range(3) if lc.get_editor_property(f"channel{i}")}
        (report.info if got == want else report.error)(f"角色光照通道 {sorted(got)}（风格要求 {sorted(want)}）")
    # 镜头
    cams = camera_bindings(cfg, seq, report)
    if cams:
        sh = shots(seq, cams, report)
        vmd = cfg.get("paths.camera_vmd")
        if vmd:
            keys, _ = read_camera(vmd)
            want = [s[0] for s in scaled_shots(keys, fps, float(cfg.get("camera.vmd_fps", 30.0)),
                                                remove=cfg.get("camera.cuts_removed", []) or [])]
            have = [s[0] for s in sh]
            if have != want:
                report.error(f"镜头切点和 VMD 不一致：VMD 有序列没有 {sorted(set(want) - set(have))[:10]}，序列多出 {sorted(set(have) - set(want))[:10]}")
            else:
                report.info(f"镜头 {len(have)} 段，与 VMD 一致")
    check_audio(cfg, seq, report)
    check_audio_sync(cfg, report)
    check_physics(cfg, report)
    check_cut_keys(cfg, seq, report)
    check_orphan_bindings(seq, report)
    check_motion_blur(cfg, report)
    check_vsm(cfg, char, report)
    check_log(report)
    # 灯光
    for L in S.get("lighting", {}).get("lights", []) if S.get("lighting", {}).get("rig") == "lights" else []:
        hits = [a for a in EAS.get_all_level_actors() if isinstance(a, unreal.Light) and a.get_actor_label() == L["label"]]
        (report.info if len(hits) == 1 else report.error)(f"灯 {L['label']}：{len(hits)} 个（应为 1）")
    # 后期
    pv = P.get("actors", {}).get("post_volume")
    if pv:
        ppv = find_actor(pv, report, "后期盒子", unreal.PostProcessVolume)
        if ppv:
            if not ppv.get_editor_property("unbound"):
                report.warn("后期盒子不是「无限范围」")
            rim = S.get("post", {}).get("rim", {})
            if rim.get("enabled"):
                bl = [str(b.get_editor_property("object").get_name()) for b in ppv.get_editor_property("settings").get_editor_property("weighted_blendables").get_editor_property("array") if b.get_editor_property("object")]
                (report.info if rim.get("material") in bl else report.error)(f"后期材质 {bl}（需要 {rim.get('material')}）")
    if (S.get("post", {}).get("rim", {}).get("enabled") or S.get("post", {}).get("matte", {}).get("enabled")) and (cvar_int("r.CustomDepth") or 0) < 1:
        report.error("r.CustomDepth 没开")
    # 材质：方案里的母材质/实例都在，且网格体槽挂的是方案里的实例
    try:
        inv, _ = build_inventory(P["paths"]["pmx"], P["paths"].get("texture_search", []), geometry=False)
        plan, _ = resolve_all(inv, cfg, report)
        mdir, idir = cfg.require("ue.material_dir"), cfg.require("ue.instance_dir")
        mesh = unreal.load_asset(cfg.require("ue.skeletal_mesh"))
        try:
            morphs = list(mesh.get_all_morph_target_names() or []) if mesh else []
        except Exception as e:
            morphs = []; report.warn(f"读不到 Morph Target 列表（{type(e).__name__}: {e}）：只核对 Skeletal Mesh 用途")
        usages = needed_usages(morphs)
        names = [m["name"] for m in plan["masters"].values()]
        if any(s["outline"].get("enabled") for s in plan["materials"]):     # 描边母材质由 materials 另建（不在 plan["masters"] 里）
            names.append(f"M_{cfg.get('ue.asset_prefix', 'MMD')}_Outline")
        report.info(f"母材质 {len(names)} 个（网格体 Morph Target {len(morphs)} 个，要求用途 {usages}）")
        for name in names:
            path = f"{mdir}/{name}"
            if not EAL.does_asset_exist(path):
                report.error(f"母材质 {path} 不存在（先跑材质脚本）"); continue
            mat = unreal.load_asset(path)
            try:
                n = MEL.get_statistics(mat).get_editor_property("num_pixel_shader_instructions")
                blind = "-nullrhi" in unreal.SystemLibrary.get_command_line().lower()      # 后台无显卡模式不编译着色器，0 条不代表失败
                if n or not blind: (report.info if n else report.error)(f"{name}：像素着色器 {n} 条指令")
                else: report.info(f"{name}：无显卡模式读不到着色器指令数，没有检查")
            except Exception as e:
                report.warn(f"{name}：读不到编译统计（{e}）")
            check_usages(MEL, unreal.MaterialUsage, usages, mat, report)
        want = {f"MI_{s['index']:02d}_{safe_name(s['name'])}" for s in plan["materials"]}
        got = [s.get_editor_property("material_interface") for s in mesh.get_editor_property("materials")] if mesh else []
        stray = [g.get_name() if g else None for g in got if not g or g.get_name() not in want]
        (report.info if not stray else report.error)(f"网格体材质槽：{len(got)} 个，不属于当前方案的 {stray[:6]}")
    except Exception as e:
        report.error(f"材质检查失败：{e}")


def check_queue(cfg, report, expect_jobs=None):
    R = cfg.style.get("render", {})
    try:
        q = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem).get_queue()
        on = [j for j in q.get_jobs() if j.is_enabled()]
        names = [j.get_editor_property("job_name") for j in on]
        exp = expect_jobs or [f"{cfg.get('project.name')}_Final"]
        if not names:
            report.error(f"渲染队列里没有勾选的任务（应为 {exp}）：先运行 render，或用 go")
        else:
            (report.info if names == exp else report.error)(f"勾选中的任务 {names}（应为 {exp}）")
        want_seq = unreal.load_asset(cfg.require("ue.sequence"))
        for j in on:
            jn0 = j.get_editor_property("job_name")
            try:      # 任务的序列软引用必须能解析到配置的序列（MRQ 渲染时按软引用加载）
                S = unreal.SystemLibrary
                got_seq = S.load_asset_blocking(S.conv_soft_obj_path_to_soft_obj_ref(j.get_editor_property("sequence")))
            except Exception as e:
                got_seq = None; report.warn(f"{jn0}：读不到任务序列（{type(e).__name__}: {e}）")
            if got_seq is None or want_seq is None or got_seq.get_path_name() != want_seq.get_path_name():
                report.error(f"{jn0}：任务序列 {j.get_editor_property('sequence').export_text()} 解析为 {got_seq}，"
                             f"应为 {cfg.require('ue.sequence')}（重新运行 render）")
            else:
                report.info(f"{jn0}：序列 {got_seq.get_path_name()}")
            c = j.get_configuration()
            o = c.find_setting_by_class(unreal.MoviePipelineOutputSetting)
            aa = c.find_setting_by_class(unreal.MoviePipelineAntiAliasingSetting)
            res = o.get_editor_property("output_resolution") if o else None
            if res and [res.x, res.y] != list(R.get("resolution", [])):
                report.error(f"{j.get_editor_property('job_name')}：分辨率 {res.x}x{res.y} ≠ 风格 {R.get('resolution')}")
            outs = [c.find_setting_by_class(getattr(unreal, k)) for k in ("MoviePipelineImageSequenceOutput_PNG", "MoviePipelineImageSequenceOutput_EXR",
                    "MoviePipelineImageSequenceOutput_JPG", "MoviePipelineImageSequenceOutput_BMP") if hasattr(unreal, k)]
            n_out = sum(1 for x in outs if x)
            want_cls = "MoviePipelineImageSequenceOutput_" + str(R.get("format", "png")).upper()
            jn = j.get_editor_property('job_name')
            if not hasattr(unreal, want_cls):
                report.error(f"{jn}：当前 UE 没有输出类 {want_cls}")
            elif not c.find_setting_by_class(getattr(unreal, want_cls)):
                report.error(f"{jn}：输出格式不是风格要求的 {R.get('format')}")
            else:
                report.info(f"{jn}：输出格式 {want_cls}")
            if res and [res.x, res.y] == list(R.get("resolution", [])):
                report.info(f"{jn}：分辨率 {res.x}x{res.y}")
            if R.get("texture_streaming"):
                go = c.find_setting_by_class(unreal.MoviePipelineGameOverrideSetting)
                tsm = getattr(unreal, "MoviePipelineTextureStreamingMethod", None)
                want_ts = getattr(tsm, TEXTURE_STREAMING.get(R["texture_streaming"], ""), None) if tsm else None
                if go is None or want_ts is None or go.get_editor_property("texture_streaming") != want_ts:
                    report.error(f"{jn}：纹理流送与风格 {R['texture_streaming']} 不一致（或枚举不可用）")
                else:
                    report.info(f"{jn}：纹理流送 {go.get_editor_property('texture_streaming')}（风格 {R['texture_streaming']}）")
            if o and o.get_editor_property("use_custom_playback_range"):
                report.info(f"{j.get_editor_property('job_name')}：自定义帧范围 [{o.get_editor_property('custom_start_frame')}, {o.get_editor_property('custom_end_frame')})（结束帧是否包含见检查清单 §10）")
            if n_out != 1:
                report.error(f"{j.get_editor_property('job_name')}：输出格式设置 {n_out} 个（应为 1）")
            if aa and aa.get_editor_property("temporal_sample_count") != R.get("temporal_samples"):
                report.error(f"{jn}：时间采样 {aa.get_editor_property('temporal_sample_count')} ≠ 风格 {R.get('temporal_samples')}")
            elif aa:
                report.info(f"{jn}：时间采样 {aa.get_editor_property('temporal_sample_count')}")
    except Exception as e:
        report.error(f"读渲染队列失败：{e}")
