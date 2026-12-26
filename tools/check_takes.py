# tools/check_takes.py — 离线检查录好的头发 / 布料动作，并对比几条录制（不需要 UE）
#
# 用法：
#   py -X utf8 tools/check_takes.py <project.toml> [录制名 ...] [--actor 标签] [--range a-b] [--limit 12] [--jobs N]
#     录制名    除主录制 physics.main_take（默认 main）外还要对比的录制；主录制总会检查
#     --range   只检查 [a, b) 帧（默认 timing.frame_range）
#     --limit   一帧内突然改变速度超过多少厘米算问题（默认 12）
#     --jobs    进程数（默认最多 8）
#
# 只有名字以该角色 bones 前缀开头的骨骼算「受物理影响」。
# 发束分组：physics.actors[].strands 写正则（要有 (?P<n>\d+) 数字组）；没写就用通用规则：
#   名字里最后一串数字当序号、其余部分相同的算一束，并且只连接有父子（祖先）关系的前后两根。
# 肢体：可选 [physics.limbs] = { "左前臂" = ["ひじ_L", "手首_L"] }；默认试常见 MMD 骨骼名。
# 镜头硬切：先看 camera.cuts（手写的帧号列表），再看 paths.camera_vmd，都没有才从 scene.json 推断（见 scene_cuts；
#   机位变化很小的切换推断不出来，实测 95 个镜头漏 6 个，要准确就写 camera.cuts）。
# 退出码：0 = 主录制在换段以外没有问题；1 = 有问题；2 = 用法或数据错误。
import array
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mmdkit import boneio, motioncheck, physics                     # noqa: E402
from mmdkit.config.loader import load_project                       # noqa: E402
from mmdkit.vmd import read_camera, scaled_shots                    # noqa: E402

GENERIC = r"(?:.*\D)?(?P<n>\d+)\D*"
BLOCK_MIN = 600          # 一个进程至少分到这么多帧，太短不值得开进程


def parse_args(argv, options):
    """options：{"--名字": 默认值}。返回 (位置参数, 选项)"""
    pos, opt, i = [], dict(options), 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            if a not in opt or i + 1 >= len(argv):
                raise ValueError(f"不认识的选项或缺少值：{a}")
            opt[a] = argv[i + 1]; i += 2
        else:
            pos.append(a); i += 1
    return pos, opt


def takes_dir(cfg): return os.path.join(cfg.require("paths.cache_dir"), "takes")


def scene_cuts(scene, move_cm=20.0, turn_deg=8.0, ratio=4.0):
    """从 scene.json 推断硬切帧：这一帧相对上一帧的位移 > move_cm、或转角 / 视角变化 > turn_deg，
    并且是前后两步里变化量的 ratio 倍以上（连续快速运镜不算）。连续两次硬切（1 帧镜头）认不出来"""
    cam, first = scene["camera"], scene["first"]
    steps = [(0.0, 0.0)]
    for a, b in zip(cam, cam[1:]):
        dot = sum(x * y for x, y in zip(a[3:6], b[3:6]))
        n = math.sqrt(sum(x * x for x in a[3:6]) * sum(x * x for x in b[3:6])) or 1.0
        turn = math.degrees(math.acos(max(-1.0, min(1.0, dot / n))))
        steps.append((math.dist(a[:3], b[:3]) / move_cm, max(turn, abs(b[9] - a[9])) / turn_deg))
    cuts = set()
    for k in range(1, len(steps)):
        near = [steps[j] for j in (k - 1, k + 1) if 0 <= j < len(steps)]
        for c in (0, 1):
            if steps[k][c] > 1.0 and steps[k][c] > ratio * max((s[c] for s in near), default=0.0):
                cuts.add(first + k)
    return cuts


def camera_cuts(cfg, scene):
    """返回 (硬切帧集合, 来源说明)"""
    vmd, own = cfg.get("paths.camera_vmd"), cfg.get("camera.cuts")
    if own:
        return set(own), "camera.cuts"
    if vmd:
        keys, _ = read_camera(vmd)
        shots = scaled_shots(keys, cfg.require("timing.fps"), cfg.get("camera.vmd_fps", 30),
                             remove=cfg.get("camera.cuts_removed", []) or [])
        return {s for s, _ in shots if s > 0}, "镜头 VMD"
    if scene:
        return scene_cuts(scene), "scene.json"
    return set(), "无（没有镜头 VMD 也没有 scene.json）"


def split_shots(cuts, lo, hi):
    """[lo, hi) 按硬切分成 [(起, 止)]，止不含"""
    b = [lo] + sorted(c for c in cuts if lo < c < hi) + [hi]
    return list(zip(b, b[1:]))


def hidden_frames(scene, label):
    rows = (scene or {}).get("actors", {}).get(label) or []
    return {scene["first"] + k for k, r in enumerate(rows) if len(r) > 7 and not r[7]}


def header(folder, take, label):
    with open(os.path.join(folder, take, label + ".json"), encoding="utf-8") as fh:
        h = json.load(fh)
    size = os.path.getsize(os.path.join(folder, take, label + ".f32"))
    want = h["count"] * len(h["bones"]) * boneio.STRIDE * 4
    if not h["bones"] or size != want:
        raise ValueError(f"{take}/{label}.f32 大小 {size}，应为 {want}（录制中途断了？）")
    return h


def load_slice(folder, take, label, h, a, b):
    """只读 [a, b) 这些帧"""
    row = len(h["bones"]) * boneio.STRIDE
    data = array.array("f")
    with open(os.path.join(folder, take, label + ".f32"), "rb") as fh:
        fh.seek((a - h["first"]) * row * 4); data.fromfile(fh, (b - a) * row)
    if sys.byteorder == "big": data.byteswap()
    return boneio.Take(h["bones"], h["parents"], a, data)


def chains_for(bones, parents, prefixes, patterns):
    """{名字: [骨骼序号…]}"""
    free = [b if physics.is_free(b, prefixes) else "" for b in bones]
    if patterns:
        return motioncheck.group_chains(free, patterns)

    def under(i, top):
        while i >= 0:
            i = parents[i]
            if i == top: return True
        return False
    out = {}
    for name, ids in motioncheck.group_chains(free, [GENERIC]).items():
        parts = [[ids[0]]]
        for i in ids[1:]:
            if under(i, parts[-1][-1]): parts[-1].append(i)
            else: parts.append([i])
        for n, p in enumerate(x for x in parts if len(x) > 1):
            out[name if not n else f"{name}~{n}"] = p
    return out


def limbs_for(index, custom):
    """{肢体名: (骨骼序号, 骨骼序号)}；返回 (肢体, 缺骨骼的自定义肢体名)"""
    if custom:
        out = {n: (index[a], index[b]) for n, (a, b) in custom.items() if a in index and b in index}
        return out, [n for n in custom if n not in out]
    out = {}
    for side, cn in (("L", "左"), ("R", "右")):
        for part, a, b in (("上臂", "腕", "ひじ"), ("前臂", "ひじ", "手首"), ("手", "手首", "中指１")):
            for x, y in ((f"{a}_{side}", f"{b}_{side}"), (cn + a, cn + b)):
                if x in index and y in index:
                    out[cn + part] = (index[x], index[y]); break
    return out, []


def _block(job):
    """检查 [a, b) 这一段（子进程里跑）。前后各多读一帧"""
    folder, take, label, h, a, b, free, chains, limbs, skip, limit = job
    t = load_slice(folder, take, label, h, max(h["first"], a - 1), min(h["first"] + h["count"], b + 1))
    need = sorted(set(free) | {i for pair in limbs.values() for i in pair})
    frames, T = motioncheck.tracks(t, need)
    # 多读的前后帧只当邻居用，所以突变和最大值都落在 [a, b) 里
    over, top = motioncheck.sudden(frames, {i: T[i] for i in free}, skip, limit)
    cross = motioncheck.crossings(frames, T, chains, limbs, skip) if chains and limbs else []
    return ([e for e in over if a <= e[0] < b], top, [e for e in cross if a <= e[0] < b])


def analyze(folder, take, label, h, lo, hi, free, chains, limbs, skip, limit, pool=None, jobs=1):
    """返回 (超限 [(帧, 骨骼, 厘米)], 最大 (帧, 骨骼, 厘米), 穿过 [(帧, 发束, 肢体)])"""
    n = max(1, min(jobs, (hi - lo) // BLOCK_MIN)) if pool else 1
    edges = [lo + (hi - lo) * k // n for k in range(n + 1)]
    work = [(folder, take, label, h, a, b, free, chains, limbs, skip, limit) for a, b in zip(edges, edges[1:])]
    over, top, cross = [], (None, None, 0.0), []
    for o, t, c in (pool.map(_block, work) if n > 1 else map(_block, work)):
        over += o; cross += c
        if t[2] > top[2]: top = t
    merged = []          # 分段边界两侧 6 帧内的同一肢体合并
    for f, names, limb in sorted(cross, key=lambda e: (e[2], e[0])):
        if merged and merged[-1][2] == limb and f - merged[-1][0] <= 6 and any(merged[-1][0] < e <= f for e in edges[1:-1]):
            merged[-1][1] = "/".join(sorted(set(merged[-1][1].split("/")) | set(names.split("/"))))
        else:
            merged.append([f, names, limb])
    return over, top, sorted(tuple(e) for e in merged)


def _inside(f, spans): return any(a <= f < b for a, b in spans)


def main(argv):
    try:
        pos, opt = parse_args(argv, {"--actor": None, "--range": None, "--limit": "12", "--jobs": None})
        if not pos:
            raise ValueError("缺少项目配置")
        limit = float(opt["--limit"])
        rng = tuple(int(x) for x in opt["--range"].split("-")) if opt["--range"] else None
        if rng and (len(rng) != 2 or rng[1] <= rng[0]):
            raise ValueError("--range 要写成 a-b，且 b > a（[a, b)，不含 b）")
        jobs = int(opt["--jobs"]) if opt["--jobs"] else min(8, os.cpu_count() or 1)
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/check_takes.py <project.toml> [录制名 ...] [--actor 标签] [--range a-b] [--limit 12]")
        return 2
    cfg = load_project(pos[0])
    ph = cfg.get("physics") or {}
    if not ph.get("actors"):
        print("项目配置没有 [[physics.actors]]"); return 2
    main_take = ph.get("main_take", "main")
    names = [main_take] + [t for t in dict.fromkeys(pos[1:]) if t != main_take]
    folder = takes_dir(cfg)
    actors = [a for a in ph["actors"] if opt["--actor"] in (None, a.get("label"))]
    if not actors:
        print(f"没有叫 {opt['--actor']} 的角色"); return 2
    pool = ProcessPoolExecutor(jobs) if jobs > 1 else None
    bad_main, broken = False, False
    try:
        for a in actors:
            label = a["label"]
            results, cover, scene_of = {}, {}, {}
            for take in names:
                try:
                    h = header(folder, take, label)
                except (OSError, ValueError, KeyError) as e:
                    print(f"[{label}] 读不到录制 {take}：{e}")
                    broken = broken or take == main_take
                    continue
                scene = boneio.load_scene(os.path.join(folder, take))
                want = rng or tuple(cfg.get("timing.frame_range") or (h["first"], h["first"] + h["count"]))
                lo, hi = max(want[0], h["first"]), min(want[1], h["first"] + h["count"])
                if hi <= lo:
                    print(f"[{label}] {take} 没有录到第 {want[0]}～{want[1] - 1} 帧")
                    broken = broken or take == main_take
                    continue
                if take == main_take and (lo, hi) != want:
                    print(f"[{label}] 注意：{take} 只录到第 {lo}～{hi - 1} 帧，要检查的是 {want[0]}～{want[1] - 1}")
                cuts, source = camera_cuts(cfg, scene)
                hide = hidden_frames(scene, label)
                # 硬切、隐藏帧和刚重新出现的帧都不比较
                skip = cuts | hide | {f + 1 for f in hide}
                free = [i for i, b in enumerate(h["bones"]) if physics.is_free(b, a.get("bones") or [])]
                if not free:
                    print(f"[{label}] {take}：没有骨骼匹配前缀 {a.get('bones')}"); broken = True; continue
                chains = chains_for(h["bones"], h["parents"], a.get("bones"), a.get("strands"))
                limbs, missing = limbs_for({b: i for i, b in enumerate(h["bones"])}, ph.get("limbs"))
                if missing: print(f"[{label}] 肢体缺骨骼，跳过：{missing}")
                if not chains: print(f"[{label}] {take}：没认出成串的发束，不检查穿过（在该角色的 strands 里写正则，例如 'HAIR_A_(?P<n>\\d+)_1_L'）")
                if not limbs: print(f"[{label}] {take}：找不到肢体骨骼，不检查穿过（写 [physics.limbs]）")
                over, top, cross = analyze(folder, take, label, h, lo, hi, free, chains, limbs, skip, limit, pool, jobs)
                results[take], cover[take], scene_of[take] = (over, cross), (lo, hi), (cuts, source)
                top_text = f"{top[2]:.1f} cm（帧 {top[0]}，{h['bones'][top[1]]}）" if top[1] is not None else "0"
                print(f"[{label}] {take}：帧 {lo}～{hi - 1}，发束 {len(chains)}，最大突变 {top_text}，"
                      f"超过 {limit:g} cm 的帧 {len(over)}，穿过肢体 " + (f"{len(cross)} 处" if chains and limbs else "没有检查"))
                for f, b, cm in sorted(over, key=lambda e: -e[2])[:5]:
                    print(f"    突变 帧 {f} {cm:.1f} cm {h['bones'][b]}")
                for f, s, limb in cross[:5]:
                    print(f"    穿过 帧 {f} {limb} ← {s}")
            if main_take not in results:
                broken = True; continue
            cuts, source = scene_of[main_take]
            spliced = a.get("takes") or []
            spans = [(t["start"], t["end"]) for t in spliced]
            over, cross = results[main_take]
            left = [e for e in over if not _inside(e[0], spans)] + [e for e in cross if not _inside(e[0], spans)]
            bad_main = bad_main or bool(left)
            print(f"[{label}] 主录制 {main_take} 在换段以外的问题：{len(left)}（硬切来源：{source}，{len(cuts)} 处）")
            if len(results) > 1:
                _compare(label, main_take, results, cover, split_shots(cuts, *cover[main_take]), spliced)
    finally:
        if pool: pool.shutdown()
    return 2 if broken else 1 if bad_main else 0


def _compare(label, main_take, results, cover, shots, spliced):
    """逐镜头对比；主录制有问题而别的录制没问题的镜头给出可粘贴的 takes"""
    picks = []
    for s, e in shots:
        cells, count = [], {}
        for take, (over, cross) in results.items():
            if not (cover[take][0] <= s and e <= cover[take][1]):
                continue
            n, m = sum(s <= x[0] < e for x in over), sum(s <= x[0] < e for x in cross)
            count[take] = (n + m, max((x[2] for x in over if s <= x[0] < e), default=0.0))
            cells.append(f"{take}: 突变 {n} 穿过 {m}")
        print(f"    镜头 [{s}, {e})  " + " | ".join(cells))
        good = sorted((v, t) for t, v in count.items() if t != main_take and v[0] == 0)
        if count.get(main_take, (0,))[0] and good and not any(t["start"] < e and s < t["end"] for t in spliced):
            picks.append(dict(start=s, end=e, take=good[0][1]))
    if not picks:
        print(f"[{label}] 没有可以直接换段改善的镜头"); return
    merged = []
    for t in sorted([dict(t) for t in spliced] + picks, key=lambda t: t["start"]):
        if merged and merged[-1]["take"] == t["take"] and merged[-1]["end"] == t["start"]:
            merged[-1]["end"] = t["end"]
        else:
            merged.append(t)
    body = ", ".join(f'{{ start = {t["start"]}, end = {t["end"]}, take = "{t["take"]}" }}' for t in merged)
    print(f"[{label}] 建议（含已有换段），粘贴到该角色的 [[physics.actors]] 里：\ntakes = [ {body} ]")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
