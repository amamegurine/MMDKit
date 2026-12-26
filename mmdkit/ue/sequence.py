# mmdkit/ue/sequence.py — 序列里的镜头信息：Camera Cuts 段 → 每帧用哪台相机、相机朝向
#   不能靠「相机有没有关键帧」推断镜头（那依赖「每帧打关键帧」的写法）；
#   要直接读 Camera Cuts 轨道（镜头的真实定义），相机朝向读关键帧，找不到关键帧的帧会报告。
import unreal

from ..timeline import split_at_cuts
from .base import find_actor, find_binding


def guid_key(guid):
    """GUID 的值键。str(Guid) 在 UE 5.8 只会输出 Python 包装对象地址。"""
    try:
        return guid.to_string()
    except Exception:
        return tuple(int(guid.get_editor_property(k)) for k in ("a", "b", "c", "d"))


def camera_bindings(cfg, seq, report):
    """返回 {相机标签: dict(actor, binding, binding_id)}；项目 actors.cameras 里的每台都必须找到"""
    out = {}
    for label in cfg.get("actors.cameras", []) or []:
        a = find_actor(label, report, f"相机 {label}", unreal.CineCameraActor)
        if a is None:
            continue
        b = find_binding(seq, a, report, f"相机 {label}")
        if b is None:
            continue
        # Camera Cut 的 MovieSceneObjectBindingID.guid 对应 BindingProxy.get_id()。
        # 不通过 seq.get_binding_id() 再绕一层；UE 5.8 下两者的绑定空间可能不同。
        out[label] = dict(actor=a, binding=b, binding_guid=b.get_id())
    return out


def shots(seq, cams, report):
    """读 Camera Cuts：返回 [(起, 止(不含), 相机标签)]"""
    cct = next((t for t in seq.get_tracks() if isinstance(t, unreal.MovieSceneCameraCutTrack)), None)
    if cct is None:
        report.error("序列里没有 Camera Cuts 轨道"); return []
    by_id = {}
    for label, c in cams.items():
        try: by_id[guid_key(c["binding_guid"])] = label
        except Exception: pass
    out, bad = [], []
    for s in sorted(cct.get_sections(), key=lambda x: x.get_start_frame()):
        bid = s.get_camera_binding_id()
        try: key = guid_key(bid.get_editor_property("guid"))
        except Exception: key = None
        label = by_id.get(key)
        if label is None:
            bad.append((s.get_start_frame(), s.get_end_frame(), key))
        out.append((s.get_start_frame(), s.get_end_frame(), label))
    if bad:
        report.error_many("Camera Cut 绑定的相机不在 actors.cameras 里", [f"{a}～{b}" for a, b, _ in bad],
                          f"相机绑定 GUID {dict((v, k) for k, v in by_id.items())}；Cut 引用的 GUID（前 3 个）{[k for _, _, k in bad[:3]]}")
    return out


def camera_keys(binding):
    """相机 Transform 关键帧：{帧: [x,y,z,roll,pitch,yaw]}（只收 6 个通道都有键的帧）"""
    tr = next((t for t in binding.get_tracks() if isinstance(t, unreal.MovieScene3DTransformTrack)), None)
    if tr is None:
        return {}
    ch = tr.get_sections()[0].get_all_channels()
    vals = [{k.get_time().frame_number.value: k.get_value() for k in ch[j].get_keys()} for j in range(6)]
    return {f: [vals[j][f] for j in range(6)] for f in vals[5] if all(f in vals[j] for j in range(6))}


def per_frame_camera(seq, cams, report, frame_range, cuts=None):
    """返回 ({帧: 相机标签}, {帧: [x,y,z,roll,pitch,yaw]}, 镜头起始帧集合, 镜头结束帧集合)"""
    sh = split_at_cuts(shots(seq, cams, report), cuts)
    if len(sh) == 1 and not cuts:
        report.warn("整个序列只有一段镜头：如果中间有硬切，把切换帧写进 camera.cuts，否则对焦和灯光会在切换处插值，出高帧率时多出错误的画面")
    keys = {label: camera_keys(c["binding"]) for label, c in cams.items()}
    owner, pose, starts, ends = {}, {}, set(), set()
    miss = 0
    for s0, s1, label in sh:
        if label is None:
            continue
        starts.add(s0); ends.add(s1 - 1)
        for f in range(max(s0, frame_range[0]), min(s1, frame_range[1])):
            owner[f] = label
            k = keys[label].get(f)
            if k is None:
                miss += 1
            else:
                pose[f] = k
    if miss:
        report.warn(f"{miss} 帧在镜头范围内但相机没有逐帧关键帧（非逐帧烘焙的相机）——依赖逐帧朝向的功能会跳过这些帧")
    return owner, pose, starts, ends
