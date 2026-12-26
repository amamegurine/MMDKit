# mmdkit/ue/render.py — 按 Style Profile [render] 排 Movie Render Queue 任务（只排队，绝不启动渲染）
#   实测：从 Python 启动渲染会在 python311.dll 崩溃；渲染窗口开着时删任务会崩（Ensure InJob）
#   → 同名任务原地复用，其余任务只取消勾选；由人在「影片渲染队列」里点「渲染（本地）」
# 所有数值来自 [render]，快门角度写进相机的动态模糊量。
import unreal

from ..render_cfg import motion_blur_current, TEXTURE_STREAMING, motion_blur_amount, custom_range
from .base import EAS, EAL, capability, find_actor, ensure_writable, save_current_level, set_prop, load_or_create, save

AA = {"none": "AAM_NONE", "tsr": "AAM_TSR", "taa": "AAM_TEMPORAL_AA", "fxaa": "AAM_FXAA", "msaa": "AAM_MSAA"}
FORMATS = {"png": "MoviePipelineImageSequenceOutput_PNG", "exr": "MoviePipelineImageSequenceOutput_EXR",
           "jpg": "MoviePipelineImageSequenceOutput_JPG", "bmp": "MoviePipelineImageSequenceOutput_BMP"}
SHUTTER = {"open": "FRAME_OPEN", "center": "FRAME_CENTER", "close": "FRAME_CLOSE"}


def _job_settings(job, cfg, R, rng, out_dir, report):
    cfgj = job.get_configuration()
    o = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineOutputSetting)
    set_prop(o, "output_directory", unreal.DirectoryPath(out_dir), report)
    set_prop(o, "output_resolution", unreal.IntPoint(*R["resolution"]), report)
    set_prop(o, "output_frame_step", 1, report)
    of = R.get("output_fps")                          # 不写 = 用序列帧率。写了 = 序列不动，只在帧与帧之间多取画面
    set_prop(o, "use_custom_frame_rate", bool(of), report)
    if of: set_prop(o, "output_frame_rate", unreal.FrameRate(int(of), 1), report)
    set_prop(o, "file_name_format", R.get("file_name_format", "{render_pass}/{frame_number}"), report)
    set_prop(o, "zero_pad_frame_numbers", int(R.get("zero_pad", 4)), report)
    set_prop(o, "override_existing_output", True, report)
    set_prop(o, "use_custom_playback_range", bool(rng), report)
    if rng:
        # 本工具的范围是半开区间 [起, 止)；UE 5.8 实测（2026-12-27 渲染日志）：custom_end_frame 不包含，两个值都按序列帧率算，和 output_frame_rate 无关
        cs, ce = custom_range(rng[0], rng[1], cfg.require("timing.frame_range"), bool(R.get("custom_end_inclusive", False)))
        set_prop(o, "custom_start_frame", cs, report); set_prop(o, "custom_end_frame", ce, report)
    dp = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineDeferredPassBase)
    passes = []
    for name in R.get("extra_passes", []) or []:
        mname = cfg.get(f"post.{name}.material", None, "style")
        mat = unreal.load_asset(f"{cfg.require('ue.material_dir')}/{mname}") if mname else None
        if not mat:
            report.error(f"额外通道 {name}：找不到材质 {mname}（先跑后期脚本）"); continue
        pp = unreal.MoviePipelinePostProcessPass(); set_prop(pp, "enabled", True, report); set_prop(pp, "material", mat, report)
        passes.append(pp)
    keep = [x for x in dp.get_editor_property("additional_post_process_materials")
            if not any(x.get_editor_property("material") == p.get_editor_property("material") for p in passes)]
    set_prop(dp, "additional_post_process_materials", keep + passes, report)
    fmt = FORMATS.get(R.get("format", "png"))
    for cls in FORMATS.values():                     # 只保留一种输出格式
        s = cfgj.find_setting_by_class(getattr(unreal, cls)) if hasattr(unreal, cls) else None
        if s and cls != fmt: cfgj.remove_setting(s)
    cfgj.find_or_add_setting_by_class(getattr(unreal, fmt))
    aa = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineAntiAliasingSetting)
    for k, v in (("spatial_sample_count", int(R.get("spatial_samples", 1))), ("temporal_sample_count", int(R.get("temporal_samples", 1))),
                 ("engine_warm_up_count", int(R.get("engine_warmup", 0))), ("render_warm_up_count", int(R.get("render_warmup", 0))),
                 ("render_warm_up_frames", bool(R.get("render_warmup_frames", False))), ("use_camera_cut_for_warm_up", bool(R.get("camera_cut_warmup", False)))):
        set_prop(aa, k, v, report)
    if R.get("aa"):
        set_prop(aa, "override_anti_aliasing", True, report)
        set_prop(aa, "anti_aliasing_method", getattr(unreal.AntiAliasingMethod, AA[R["aa"]]), report)
    cam = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineCameraSetting)
    set_prop(cam, "shutter_timing", getattr(unreal.MoviePipelineShutterTiming, SHUTTER[R.get("shutter_timing", "center")]), report)
    go = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineGameOverrideSetting)
    set_prop(go, "cinematic_quality_settings", bool(R.get("cinematic_quality", True)), report)
    set_prop(go, "use_lod_zero", bool(R.get("lod_zero", True)), report)
    if R.get("texture_streaming"):
        tsm = getattr(unreal, "MoviePipelineTextureStreamingMethod", None)
        v = getattr(tsm, TEXTURE_STREAMING[R["texture_streaming"]], None) if tsm else None
        if v is None:
            report.error(f"render.texture_streaming = {R['texture_streaming']!r}：当前 UE 没有 MoviePipelineTextureStreamingMethod.{TEXTURE_STREAMING[R['texture_streaming']]}")
        else:
            set_prop(go, "texture_streaming", v, report)
            if go.get_editor_property("texture_streaming") != v:
                report.error(f"纹理流送设置后读回不一致（{go.get_editor_property('texture_streaming')} ≠ {v}）")
    cv = cfgj.find_or_add_setting_by_class(unreal.MoviePipelineConsoleVariableSetting)
    for k, v in (R.get("cvars") or {}).items():
        try: cv.add_or_update_console_variable(k, float(v))
        except Exception as e: report.error(f"控制台变量 {k}：{e}")


def _save_queue_asset(cfg, queue, report):
    """渲染队列是 transient（关编辑器就没了）：把队列复制保存成资产 <content_root>/MRQ_<项目>，需要时在影片渲染队列里载入。
    API 依据：MoviePipelineQueue.copy_from(queue)。UE 5.8.3 实测（2026-10-18）：Python 没有暴露 MoviePipelineQueueFactory，
    但 AssetTools.create_asset(name, folder, MoviePipelineQueue, None)（不传工厂）能创建队列资产 → 有工厂类就用，没有就传 None"""
    path = f"{cfg.require('ue.content_root')}/MRQ_{cfg.require('project.name')}"
    if not hasattr(unreal.MoviePipelineQueue, "copy_from"):
        report.warn("队列资产持久化：当前 UE 的 Python 没有 MoviePipelineQueue.copy_from，跳过"
                    "（队列仍是临时的；可在影片渲染队列窗口里手动「保存为资产」）")
        return
    fac_cls = getattr(unreal, "MoviePipelineQueueFactory", None)
    try:
        asset = load_or_create(path, unreal.MoviePipelineQueue, fac_cls() if fac_cls else None, report)
        if asset is None:
            report.warn(f"队列资产持久化：创建 {path} 失败（create_asset 返回空），跳过；可在影片渲染队列窗口里手动「保存为资产」")
            return
        asset.copy_from(queue)
        save(asset); report.touch(asset)
        report.info(f"队列已另存为资产 {path}（影片渲染队列 → 载入 可恢复）")
    except Exception as e:
        report.warn(f"队列资产持久化失败：{type(e).__name__}: {e}")


def plan(cfg, report, jobs=None):
    """只读计划（Dry Run 也完整执行）：插件、枚举、输出格式类、额外通道材质、相机、是否正在渲染"""
    R = cfg.style.get("render", {})
    if not R.get("resolution"):
        report.error("[render] resolution 没设")
    if not hasattr(unreal, "MoviePipelineQueueSubsystem"):
        report.error("没有开 Movie Render Queue 插件"); return None
    sub = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    if sub.is_rendering():
        report.error("正在渲染，不能改队列")
    fmt = FORMATS.get(R.get("format", "png"))
    if fmt is None or not hasattr(unreal, fmt):
        report.error(f"render.format = {R.get('format')!r}：当前 UE 没有输出类 {fmt}")
    if R.get("aa"):
        capability(report, f"AntiAliasingMethod.{AA.get(R['aa'], '?')}", f"render.aa = {R['aa']}")
    capability(report, f"MoviePipelineShutterTiming.{SHUTTER.get(R.get('shutter_timing', 'center'), '?')}", "快门时机")
    if R.get("texture_streaming"):
        tsm = getattr(unreal, "MoviePipelineTextureStreamingMethod", None)
        want = TEXTURE_STREAMING.get(R["texture_streaming"])
        if want is None:
            report.error(f"render.texture_streaming = {R['texture_streaming']!r} 不合法（可选 {sorted(TEXTURE_STREAMING)}）")
        elif tsm is None or getattr(tsm, want, None) is None:
            report.error(f"render.texture_streaming = {R['texture_streaming']!r}：当前 UE 没有 MoviePipelineTextureStreamingMethod.{want}")
    for _n, _o, _r in (jobs or []):
        if _r:
            try:
                custom_range(_r[0], _r[1], cfg.require("timing.frame_range"), bool(R.get("custom_end_inclusive", False)))
            except ValueError as e:
                report.error(f"任务 {_n}：{e}")
    for name in R.get("extra_passes", []) or []:
        mname = cfg.get(f"post.{name}.material", None, "style")
        path = f"{cfg.require('ue.material_dir')}/{mname}" if mname else None
        if not path or not EAL.does_asset_exist(path):
            report.error(f"额外通道 {name}：找不到材质 {path}（先跑 post）")
    cams = []
    if "shutter_angle" in R:
        for label in cfg.get("actors.cameras", []) or []:
            a = find_actor(label, report, f"相机 {label}", unreal.CineCameraActor)
            if a is not None: cams.append(a)
    name = f"{cfg.require('project.name')}_Final"
    jobs = jobs or [(name, cfg.require("paths.output_dir"), None)]
    if R.get("resolution"):
        report.info(f"渲染计划：{[j[0] for j in jobs]}，{R['resolution'][0]}x{R['resolution'][1]} {R.get('format')}，"
                    f"{R.get('output_fps') or cfg.require('timing.fps')} 帧/秒，时间采样 {R.get('temporal_samples')}，AA {R.get('aa')}，快门 {R.get('shutter_angle')}° {R.get('shutter_timing')}")
    if cams:
        report.plan(f"相机动态模糊量 = 快门 {R['shutter_angle']}° / 360 → {[a.get_actor_label() for a in cams]}")
    if R.get("save_queue_asset"):
        report.plan(f"队列另存为资产 {cfg.require('ue.content_root')}/MRQ_{cfg.require('project.name')}（render.save_queue_asset）")
    report.plan(f"新建/更新队列任务 {[j[0] for j in jobs]}，其余任务取消勾选（不删除、不渲染）")
    # 任务里的序列必须写完整对象路径（/Game/A/B.B）：UE 5.8.3 实测（2026-10-18）只写包路径 /Game/A/B 时，
    # 软引用解析（SystemLibrary.load_asset_blocking）返回 None，而地图（world.get_path_name()）能解析
    seq_asset = unreal.load_asset(cfg.require("ue.sequence"))
    if seq_asset is None:
        report.error(f"找不到序列 {cfg.require('ue.sequence')}"); seq_path = None
    else:
        seq_path = seq_asset.get_path_name()
    return dict(R=R, sub=sub, jobs=jobs, cams=cams, seq_path=seq_path)


def apply(cfg, p, report):
    ensure_writable(cfg, report)
    R, sub, jobs = p["R"], p["sub"], p["jobs"]
    want_mb = motion_blur_amount(R["shutter_angle"]) if p["cams"] else None
    cams_changed = 0
    for a in p["cams"]:                               # 5.8：时间采样的快门长度 = 相机后期的动态模糊量
        cc = a.get_cine_camera_component(); pp = cc.get_editor_property("post_process_settings")
        if motion_blur_current(pp.get_editor_property("override_motion_blur_amount"), pp.get_editor_property("motion_blur_amount"), want_mb):
            report.info(f"相机 {a.get_actor_label()} 动态模糊量已是 {want_mb:.4f}，不写入")
            continue
        pp.set_editor_property("override_motion_blur_amount", True)
        pp.set_editor_property("motion_blur_amount", want_mb)
        report.action(f"相机 {a.get_actor_label()} 动态模糊量")
        cc.set_editor_property("post_process_settings", pp)
        cams_changed += 1
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    queue = sub.get_queue()
    old = {j.get_editor_property("job_name"): j for j in queue.get_jobs()}
    used = set()
    for jname, out_dir, rng in jobs:
        job = old.get(jname)
        if job is None:
            report.action(f"新建队列任务 {jname}"); job = queue.allocate_new_job(unreal.MoviePipelineExecutorJob)
        else:
            report.action(f"更新队列任务 {jname}")
        used.add(jname)
        job.set_editor_property("job_name", jname)
        try: job.set_is_enabled(True)
        except Exception: pass
        job.set_editor_property("sequence", unreal.SoftObjectPath(p["seq_path"]))
        job.set_editor_property("map", unreal.SoftObjectPath(world.get_path_name()))
        _job_settings(job, cfg, R, rng, out_dir, report)
    for n, j in old.items():
        if n not in used:
            try: j.set_is_enabled(False)
            except Exception as e: report.warn(f"取消勾选 {n} 失败：{e}")
    if R.get("save_queue_asset"):
        _save_queue_asset(cfg, queue, report)
    if cams_changed:                                  # 队列在编辑器子系统里，不属于关卡；只有相机改了才需要存关卡
        save_current_level(report)
    else:
        report.info("关卡里没有改动（相机动态模糊量已一致），不保存关卡")
    report.info("队列已排好：打开「窗口 → 电影渲染 → 影片渲染队列」，确认后点「渲染（本地）」（脚本不会自动开始渲染）")


def run(cfg, report, dry_run, jobs=None):
    """jobs: None = 全片一个任务；或 [(名字, 输出目录, (起, 止)), ...]"""
    p = plan(cfg, report, jobs)
    report.raise_if_errors("渲染排队（计划）")
    if dry_run:
        return
    apply(cfg, p, report)
