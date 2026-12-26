# mmdkit/ue/play.py — 真正播放序列来取数据：record（录骨骼）和 stills（出小图）。只能由 tools/ue_headless.py 启动
#
# 为什么要播放：头发 / 布料物理按帧累积，跳到某一帧看不到真实结果；必须固定步长、一帧一帧地走。
#   启动器会加 -UseFixedTimeStep -FPS=<timing.fps>，并设 MMDKIT_HEADLESS=1。编辑器里直接运行会拒绝（真实时间不稳定，结果不可重复）。
# 做法：放一个临时 LevelSequenceActor → 进 PIE → 每个引擎帧把序列推进一帧。推进后要到下一个引擎帧才求值完，所以读到的是上一帧。
# 不保存任何资产；关卡改动只在内存里，进程结束就没了。
import array
import json
import os
import runpy
import time
import traceback

import unreal

from .. import boneio, physics as P
from ..report import FlowError
from . import physics as ue_physics
from .base import EAS, find_actor

TAG = "MMDKit_Play"
G = unreal.GameplayStatics


def _headless(report):
    line = unreal.SystemLibrary.get_command_line().lower()
    if os.environ.get("MMDKIT_HEADLESS") != "1" or "-usefixedtimestep" not in line:
        report.error("这个步骤要逐帧播放整段序列，请在编辑器外面用 tools/ue_headless.py 启动")
        raise FlowError("需要后台启动")


def _range(cfg, text, report):
    fr = cfg.require("timing.frame_range")
    if not text: return fr[0], fr[1]
    try: a, z = (int(x) for x in str(text).split("-"))
    except ValueError: a = z = -1
    if not fr[0] <= a < z <= fr[1]:
        report.error(f"--range = {text!r}：写成 起-止（止不包含），并落在 {fr} 里"); raise FlowError("帧范围不对")
    return a, z


class Player:
    """on_start(world, self)；on_frame(world, frame)；on_end()。结束或出错都会调用 done()"""
    def __init__(self, cfg, report, start, end, on_start, on_frame, on_end, done):
        self.cfg, self.report, self.end, self.f = cfg, report, end, start - 1
        self.start, self.on_start, self.on_frame, self.on_end, self.done = start, on_start, on_frame, on_end, done
        self.world = self.player = None; self.wait = time.time() + 10; self.playing = self.closed = False
        self.les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem); self.ues = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
        seq = unreal.load_asset(cfg.require("ue.sequence")); a = EAS.spawn_actor_from_class(unreal.LevelSequenceActor, unreal.Vector(0, 0, 0))
        a.set_sequence(seq); a.tags = [TAG]; s = a.get_editor_property("playback_settings"); s.set_editor_property("auto_play", False); a.set_editor_property("playback_settings", s)
        self.t0 = time.time(); self.handle = unreal.register_slate_post_tick_callback(self.tick)

    def goto(self, f):
        p = unreal.MovieSceneSequencePlaybackParams(); p.set_editor_property("position_type", unreal.MovieScenePositionType.FRAME)
        p.set_editor_property("frame", unreal.FrameTime(unreal.FrameNumber(f))); p.set_editor_property("update_method", unreal.UpdatePositionMethod.PLAY); self.player.set_playback_position(p)

    def close(self, ok):
        if self.closed: return
        self.closed = True; unreal.unregister_slate_post_tick_callback(self.handle)
        try:
            if ok: self.on_end(); self.report.info(f"播放 {self.end - self.start} 帧，用时 {time.time() - self.t0:.0f} 秒")
        except Exception as e: self.fail(e)
        self.done()

    def fail(self, e):
        self.report.error(f"{type(e).__name__}: {e}")
        for line in traceback.format_exc().rstrip().splitlines(): self.report._emit("error", "  " + line)

    def tick(self, dt):
        if self.closed or time.time() < self.wait: return
        try:
            if not self.playing: self.les.editor_request_begin_play(); self.playing = True; return
            w = self.ues.get_game_world()
            if not w: return
            if self.world is None:
                self.world = w; a = next(x for x in G.get_all_actors_of_class(w, unreal.LevelSequenceActor) if TAG in [str(t) for t in x.tags])
                self.player = a.get_editor_property("sequence_player"); pawn = G.get_player_pawn(w, 0)
                if pawn: pawn.set_actor_hidden_in_game(True)                              # PIE 自动生成的默认玩家（一个灰球），不能进画面
                self.on_start(w); return
            shown = self.f; self.f += 1; self.goto(min(self.f, self.end - 1))
            if shown >= self.start: self.on_frame(w, shown)
            if shown >= self.end - 1: self.close(True)
        except Exception as e:
            self.fail(e); self.close(False)


def _game_actor(w, editor_actor):
    """PIE 里的角色：按标签找（PIE 会保留 Actor 标签）"""
    lab = editor_actor.get_actor_label(); hits = [x for x in G.get_all_actors_of_class(w, unreal.SkeletalMeshActor) if x.get_actor_label() == lab]
    if len(hits) != 1: raise RuntimeError(f"播放世界里 {lab} 有 {len(hits)} 个")
    return hits[0]


def _camera(w):
    m = G.get_player_camera_manager(w, 0); p, r = m.get_camera_location(), m.get_camera_rotation(); f, u = r.get_forward_vector(), r.get_up_vector()
    return [round(float(x), 5) for x in (p.x, p.y, p.z, f.x, f.y, f.z, u.x, u.y, u.z, m.get_fov_angle())]


def _setup(path, report):
    """--setup=<脚本.py>：播放前在内存里改设置（试物理参数用），不保存"""
    if path: report.info(f"播放前运行 {path}"); runpy.run_path(path, run_name="mmdkit_setup")


def record(cfg, report, opts, done):
    """录骨骼。--take=<名字> --range=起-止 --actor=<标签> --setup=<脚本>。返回 True = 已开始，结束时调用 done"""
    _headless(report); ph = ue_physics.config(cfg, report); take = opts.get("take") or ph.get("main_take", "main"); a0, z0 = _range(cfg, opts.get("range"), report)
    if not P.take_name_ok(take): report.error("--take 只能用英文、数字、_ 和 -")
    acts = [a for a in ph["actors"] if opts.get("actor") in (None, a["label"])]
    if not acts: report.error(f"[physics] 里没有 {opts.get('actor')}")
    ed = {a["label"]: find_actor({"label": a["label"]}, report, f"角色 {a['label']}", unreal.SkeletalMeshActor) for a in acts}
    report.raise_if_errors("录制（计划）"); out = os.path.join(ue_physics.takes_dir(cfg), take)
    report.plan(f"录制 {list(ed)} 第 {a0}～{z0 - 1} 帧 → {out}")
    if report.dry_run: return False
    ue_physics.switch(cfg, report, "live"); _setup(opts.get("setup"), report)           # 录的是物理本身，不是上次烘焙的结果
    st = {}; cam = []; tr = {k: [] for k in ed}

    def on_start(w):
        for k, e in ed.items():
            c = _game_actor(w, e); m = c.skeletal_mesh_component; m.set_editor_property("visibility_based_anim_tick_option", unreal.VisibilityBasedAnimTickOption.ALWAYS_TICK_POSE_AND_REFRESH_BONES)
            names = [str(m.get_bone_name(i)) for i in range(m.get_num_bones())]; ix = {n: i for i, n in enumerate(names)}
            st[k] = (c, m, names, [ix.get(str(m.get_parent_bone(n)), -1) for n in names], array.array("f"))

    def on_frame(w, f):
        cam.append(_camera(w)); sp = unreal.RelativeTransformSpace
        for k, (c, m, names, parents, buf) in st.items():
            for i, n in enumerate(names):
                t = m.get_socket_transform(n, sp.RTS_PARENT_BONE_SPACE if parents[i] >= 0 else sp.RTS_COMPONENT); p, q, s = t.translation, t.rotation, t.scale3d
                buf.extend((p.x, p.y, p.z, q.x, q.y, q.z, q.w, s.x, s.y, s.z))
            t = m.get_world_transform(); p, q = t.translation, t.rotation
            tr[k].append([round(float(x), 5) for x in (p.x, p.y, p.z, q.x, q.y, q.z, q.w)] + [not c.get_editor_property("hidden")])

    def on_end():
        for k, (c, m, names, parents, buf) in st.items():
            t = boneio.Take(names, parents, a0, buf); boneio.save_take(out, k, t); report.info(f"{k}：{t.count} 帧 × {len(names)} 根骨骼")
        # 分角色并行录制时各写各的，读的时候合并
        with open(os.path.join(out, f"scene_{opts['actor']}.json" if opts.get("actor") else "scene.json"), "w", encoding="utf-8") as fh: json.dump(dict(first=a0, camera=cam, actors=tr), fh, ensure_ascii=False)
        report.info(f"录制完成 → {out}")
    Player(cfg, report, a0, z0, on_start, on_frame, on_end, done); return True


def stills(cfg, report, opts, done):
    """按顺序播放并在指定帧出小图。--frames=1,2,3 或 --every=150；--size=960x540；--lead=60（提前几帧开始播，让物理和时域效果稳定）；
    --alone：另出「只有角色」和「空」两张，供 tools/contact_sheet.py 量脸的亮度；--out=<文件夹>"""
    _headless(report); fr = cfg.require("timing.frame_range")
    try:
        want = sorted({int(x) for x in str(opts["frames"]).split(",")}) if opts.get("frames") else list(range(fr[0], fr[1], int(opts.get("every") or 150)))
        w_, h_ = (int(x) for x in str(opts.get("size") or "960x540").split("x")); lead = int(opts.get("lead") or 60)
    except ValueError: report.error("--frames / --every / --size / --lead 写法不对"); raise FlowError("参数不对")
    if not want or want[0] < fr[0] or want[-1] >= fr[1]: report.error(f"要出的帧必须落在 {fr} 里")
    out = os.path.abspath(opts.get("out") or os.path.join(cfg.require("paths.cache_dir"), "stills")); report.raise_if_errors("出小图（计划）")
    report.plan(f"{len(want)} 张 {w_}×{h_} 小图 → {out}")
    if report.dry_run: return False
    os.makedirs(out, exist_ok=True); _setup(opts.get("setup"), report); wanted = set(want); st, rows = {}, []; head = cfg.get("bones.head")
    cap = EAS.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 100)); cap.tags = [TAG]; c = cap.capture_component2d
    for k, v in (("capture_every_frame", False), ("capture_on_movement", False), ("always_persist_rendering_state", True), ("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)): c.set_editor_property(k, v)
    pp = c.get_editor_property("post_process_settings")                                  # 场景捕捉默认不带 Lumen，要明确打开才和镜头里一样
    for k, v in (("dynamic_global_illumination_method", unreal.DynamicGlobalIlluminationMethod.LUMEN), ("reflection_method", unreal.ReflectionMethod.LUMEN)):
        pp.set_editor_property("override_" + k, True); pp.set_editor_property(k, v)
    c.set_editor_property("post_process_settings", pp); c.set_editor_property("post_process_blend_weight", 1.0)

    def on_start(w):
        st["cap"] = next(x for x in G.get_all_actors_of_class(w, unreal.SceneCapture2D) if TAG in [str(t) for t in x.tags])
        st["rt"] = unreal.RenderingLibrary.create_render_target2d(w, w_, h_, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB); st["cap"].capture_component2d.set_editor_property("texture_target", st["rt"])
        st["chars"] = list(G.get_all_actors_of_class(w, unreal.SkeletalMeshActor))

    def shoot(w, name, n):
        for _ in range(n): st["cap"].capture_component2d.capture_scene()
        unreal.RenderingLibrary.export_render_target(w, st["rt"], out, name); return name

    def on_frame(w, f):
        if f not in wanted: return
        m = G.get_player_camera_manager(w, 0); st["cap"].set_actor_location_and_rotation(m.get_camera_location(), m.get_camera_rotation(), False, True); cc = st["cap"].capture_component2d; cc.set_editor_property("fov_angle", m.get_fov_angle())
        row = dict(frame=f, file=shoot(w, f"{f:05d}.png", 4), camera=_camera(w), actors={}); on = []
        for x in st["chars"]:
            vis = not x.get_editor_property("hidden"); on += [x] if vis else []; k = x.skeletal_mesh_component; p = k.get_socket_location(head) if head and k.does_socket_exist(head) else None
            row["actors"][x.get_actor_label()] = dict(visible=vis, head=[round(p.x, 2), round(p.y, 2), round(p.z, 2)] if p else None)
        if opts.get("alone"):
            cc.set_editor_property("primitive_render_mode", unreal.SceneCapturePrimitiveRenderMode.PRM_USE_SHOW_ONLY_LIST); cc.set_editor_property("show_only_actors", on); row["alone"] = shoot(w, f"alone_{f:05d}.png", 2)
            cc.set_editor_property("show_only_actors", [st["cap"]]); row["empty"] = shoot(w, f"empty_{f:05d}.png", 2); cc.set_editor_property("primitive_render_mode", unreal.SceneCapturePrimitiveRenderMode.PRM_RENDER_SCENE_PRIMITIVES)
        rows.append(row)

    def on_end():
        part = f"stills_{want[0]:05d}.json"                                              # 分几个进程出图时各写各的
        with open(os.path.join(out, part), "w", encoding="utf-8") as fh: json.dump(dict(size=[w_, h_], frames=rows), fh, ensure_ascii=False)
        miss = [r["file"] for r in rows if not os.path.isfile(os.path.join(out, r["file"]))]
        if miss or len(rows) != len(want): report.error(f"应出 {len(want)} 张，缺 {miss or len(want) - len(rows)}")
        else: report.info(f"出图 {len(rows)} 张 → {out}")
    Player(cfg, report, max(fr[0], want[0] - lead), want[-1] + 1, on_start, on_frame, on_end, done); return True
