# mmdkit/ue/cutkeys.py — cuts 步骤：把切镜前一帧的关键帧改成「保持」，避免高帧率出片时多出一张新旧镜头混在一起的画面
#   只改关键帧的插值方式，不改数值、不增删关键帧和轨道。判断规则在 mmdkit/cutkeys.py
import unreal

from .. import cutkeys
from .base import EAL, ensure_writable, save
from .lifecycle import refresh_sequencer
from .sequence import camera_bindings, shots

HOLD = unreal.RichCurveInterpMode.RCIM_CONSTANT
RATE = unreal.MovieSceneTimeUnit.DISPLAY_RATE


def cut_frames(cfg, seq, report):
    """硬切帧：camera.cuts，没写就读 Camera Cuts 轨道"""
    cuts = cfg.get("camera.cuts") or [s[0] for s in shots(seq, camera_bindings(cfg, seq, report), report)]
    return set(cuts) - {cfg.require("timing.frame_range")[0]}


def _frame(k): return k.get_time(RATE).frame_number.value


def _is_camera(b):
    try: cls = b.get_possessed_object_class()
    except Exception: return False
    return bool(cls) and any(unreal.MathLibrary.class_is_child_of(cls, k.static_class()) for k in (unreal.CameraActor, unreal.CameraComponent))


def _tracks(seq):
    """[(谁, 轨道, 组)]：一台相机的位置、焦距、对焦算一组，其余每条轨道一组（组 = None）"""
    for t in seq.get_tracks(): yield "序列", t, None
    for b in seq.get_bindings():
        p = b.get_parent(); p = p if p and p.is_valid() else None; name = str(b.get_display_name())
        for t in b.get_tracks(): yield f"{p.get_display_name()}/{name}" if p else name, t, str((p or b).get_display_name()) if _is_camera(b) else None


def scan(seq, cuts):
    """[(谁, 轨道, 名字, [要改的键], {帧})]"""
    groups = {}
    for who, t, cam in _tracks(seq):
        mpc = isinstance(t, unreal.MovieSceneMaterialParameterCollectionTrack)
        for i, s in enumerate(t.get_sections()):
            every = s.get_all_channels(); names = {str(c.channel_name) for c in every}
            for j, c in enumerate(every):
                if not hasattr(c, "get_keys"): continue
                ks = sorted((k for k in c.get_keys() if hasattr(k, "get_interpolation_mode")), key=_frame)       # 开关、文字类的键没有插值
                if len(ks) < 2: continue
                name = str(c.channel_name) if mpc else str(t.get_display_name())                                  # 材质参数按参数名分组
                if mpc and name[-1:] in "RGBA" and all(name[:-1] + x in names for x in "RGB"): name = name[:-1]    # 颜色参数的通道名是 参数名 + R/G/B/A
                groups.setdefault(("相机", cam) if cam else (who, t.get_name(), i, name if mpc else ""), {})[(who, t.get_name(), i, j)] = (t, name, ks)
    out = {}
    for chans in groups.values():
        hold = cutkeys.to_hold({n: [(_frame(k), float(k.get_value()), k.get_interpolation_mode() == HOLD) for k in ks] for n, (_, _, ks) in chans.items()}, cuts)
        for n, fs in hold.items():
            t, name, ks = chans[n]; row = out.setdefault((n[0], n[1], name), (n[0], t, name, [], set())); fs = set(fs)
            row[3].extend(k for k in ks if _frame(k) in fs); row[4].update(fs)
    return list(out.values())


def _text(frames):
    fs = sorted(frames); return "、".join(map(str, fs[:6])) + (f" … 共 {len(fs)} 处" if len(fs) > 6 else "")


def check(cfg, seq, report):
    """体检用（只读）：出片帧率高于序列时才有影响"""
    of, fps = cfg.get("render.output_fps", None, "style"), cfg.require("timing.fps")
    if not of or of <= fps: return
    bad = scan(seq, cut_frames(cfg, seq, report))
    if not bad: report.info(f"切镜处的关键帧都是保持的（{fps} 帧序列出 {of} 帧画面）"); return
    report.warn(f"{of} 帧出片时，有 {len({f for x in bad for f in x[4]})} 个切镜前会多一张糊掉或光不对的画面：{'；'.join(f'{w} {n}' for w, _, n, _, _ in bad[:5])}。先跑 cuts")


def run(cfg, report, dry_run=False, save_it=False):
    seq = unreal.load_asset(cfg.require("ue.sequence"))
    if not isinstance(seq, unreal.LevelSequence): report.error(f"找不到序列 {cfg.require('ue.sequence')}")
    report.raise_if_errors("切镜关键帧")
    cuts = cut_frames(cfg, seq, report)
    if not cuts: report.error("不知道哪几帧是硬切：在项目配置里写 camera.cuts")
    report.raise_if_errors("切镜关键帧（计划）")
    found = scan(seq, cuts)
    for who, _, name, keys, frames in found: report.plan(f"{who}「{name}」：{len(keys)} 个键改成保持，在第 {_text(frames)} 帧")
    if not found: report.info(f"{len(cuts)} 个硬切前的关键帧都没有问题，不用改"); return
    if dry_run: return
    ensure_writable(cfg, report)
    for who, t, name, keys, _ in found:
        report.action(f"{who}「{name}」：{len(keys)} 个键"); t.modify(True)
        for k in keys: k.set_interpolation_mode(HOLD)
    left = scan(seq, cuts)
    if left: report.error(f"改完再查，还有 {len(left)} 处没改成：{[(w, n) for w, _, n, _, _ in left[:5]]}")
    report.raise_if_errors("切镜关键帧（执行）")
    refresh_sequencer(); report.touch(seq)
    if save_it: report.action("保存序列"); save(seq)
