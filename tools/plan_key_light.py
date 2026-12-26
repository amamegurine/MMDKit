# tools/plan_key_light.py — 按录制的头部朝向，给每个镜头挑主光角度（不需要 UE）
#
# 用法：
#   py -X utf8 tools/plan_key_light.py <project.toml> [--take main] [--actor 标签] [--out 文件.toml]
# 需要 <cache_dir>/takes/<录制>/ 里的角色数据和 scene.json（镜头朝向、角色位置、是否显示）。
# 骨骼名取项目 [bones]：head、neck、eyes（多组候选，第一组两根都在的生效）。
# 结果是 [style_overrides.lighting.shot_overrides]，贴进项目配置。
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mmdkit import boneio, keylight                                        # noqa: E402
from mmdkit.config.loader import load_project                              # noqa: E402
from check_takes import parse_args, takes_dir, camera_cuts, split_shots    # noqa: E402

SAMPLES = 5


def face_bones(take, cfg):
    """(左眼, 右眼, 头, 颈) 的骨骼序号；缺了返回 None"""
    head, neck = cfg.get("bones.head", "頭"), cfg.get("bones.neck", "首")
    for pair in cfg.get("bones.eyes", [["目_L", "目_R"], ["左目", "右目"]]):
        names = (*pair, head, neck)
        if all(n in take.index for n in names):
            return tuple(take.index[n] for n in names)
    return None


def to_world(row, p):
    """row：scene.json 里角色的一帧 [x,y,z, qx,qy,qz,qw, 是否显示]"""
    r = boneio.quat_rotate(row[3:7], p)
    return tuple(r[i] + row[i] for i in range(3))


def sample_frames(s, e, n=SAMPLES):
    return sorted({s + (e - 1 - s) * (2 * k + 1) // (2 * n) for k in range(n)})


def plan(scene, actors, shots):
    """actors：{标签: (take, 四根骨骼序号)}。返回 {镜头起始帧: plan_shot 结果}，结果里多一个 actor"""
    out = {}
    for s, e in shots:
        samples = {label: [] for label in actors}
        front = {label: 0.0 for label in actors}
        for f in sample_frames(s, e):
            k = f - scene["first"]
            if not 0 <= k < len(scene["camera"]):
                continue
            cam = scene["camera"][k]; fwd = tuple(cam[3:6])
            for label, (take, ids) in actors.items():
                rows = scene.get("actors", {}).get(label)
                if not rows or k >= len(rows) or not rows[k][7] or not take.first <= f <= take.last:
                    continue
                p = take.positions(f, list(ids))
                l, r, head, neck = (to_world(rows[k], p[i]) for i in ids)
                samples[label].append((keylight.face_direction(l, r, head, neck), fwd))
                d = [head[i] - cam[i] for i in range(3)]
                n = sum(x * x for x in d) ** .5 or 1.0
                front[label] += sum(d[i] * fwd[i] for i in range(3)) / n
        seen = [x for x in actors if samples[x]]
        if not seen:
            continue
        # 同时在场的几个角色里，取出现样本最多、最靠镜头中心的那个
        best = max(seen, key=lambda x: (len(samples[x]), front[x] / len(samples[x])))
        out[s] = dict(keylight.plan_shot(samples[best]), actor=best)
    return out


def main(argv):
    try:
        pos, opt = parse_args(argv, {"--take": None, "--actor": None, "--out": None})
        if len(pos) != 1:
            raise ValueError("需要一个项目配置")
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/plan_key_light.py <project.toml> [--take main] [--actor 标签] [--out 文件.toml]")
        return 2
    cfg = load_project(pos[0])
    name = opt["--take"] or cfg.get("physics.main_take", "main")
    folder = os.path.join(takes_dir(cfg), name)
    scene = boneio.load_scene(folder)
    if not scene:
        print(f"没有 {os.path.join(folder, 'scene.json')}：先在 UE 里录制"); return 2
    labels = [opt["--actor"]] if opt["--actor"] else list(scene.get("actors", {}))
    actors = {}
    for label in labels:
        try:
            take = boneio.load_take(folder, label)
        except (OSError, ValueError, KeyError) as e:
            print(f"读不到 {label} 的录制：{e}"); continue
        ids = face_bones(take, cfg)
        if ids is None:
            print(f"{label}：[bones] 里的 head / neck / eyes 在录制里找不全，跳过"); continue
        actors[label] = (take, ids)
    if not actors:
        print("没有可用的角色"); return 2
    cuts, source = camera_cuts(cfg, scene)
    lo, hi = cfg.get("timing.frame_range") or (scene["first"], scene["first"] + len(scene["camera"]))
    result = plan(scene, actors, split_shots(cuts, lo, hi))
    if not result:
        print("没有任何镜头能取到样本"); return 2
    print(f"镜头硬切来源：{source}；排好 {len(result)} 个镜头。脸受光最差的几个（-1 背光 ～ 1 正对光）：")
    for s, p in sorted(result.items(), key=lambda x: x[1]["face"])[:8]:
        print(f"  镜头起始帧 {s}（{p['actor']}）：yaw {p['yaw']:.0f}，pitch {p['pitch']:.0f}，"
              f"最差受光 {p['face']:.2f}，脸正对镜头 {p['seen']:.2f}")
    follow = [x["label"] for x in cfg.style.get("lighting", {}).get("lights", []) if x.get("follow") == "camera"]
    text = keylight.to_toml(result, follow[0] if follow else None)
    if follow: print(f"主光：{follow[0]}（跟随镜头的灯里写在最前面的一盏）")
    if opt["--out"]:
        with open(opt["--out"], "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"已写入 {opt['--out']}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
