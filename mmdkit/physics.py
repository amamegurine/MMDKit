# mmdkit/physics.py — 「物理烘焙」的配置检查和换段计算（纯 Python，离线可测）
#
#   [physics]
#   main_take = "main"                       # 整首歌的那条录制
#   [[physics.actors]]
#   label = "Miku"                           # 关卡里角色 Actor 的标签
#   animation = "/Game/.../A_Dance"          # 原来的动画（实时物理时播这条，不会被改动）
#   baked = "/Game/.../A_Dance_Baked"        # 烘焙结果写到这里
#   bones = ["Tail", "スカート"]              # 受物理影响的骨骼名前缀
#   takes = [{ start = 1354, end = 1393, take = "fix1" }]   # 这几个镜头改用另一条录制，[start, end)
#
# 为什么要换段：头发、裙子的模拟是混沌的，同一套参数从不同的帧开始算，快速动作处结果不同。
#   某个镜头出问题时，另录几条只覆盖这个镜头的 take，挑好的换进去；接缝放在镜头硬切处就看不见。
import re

SAFE = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"


def _int(v): return isinstance(v, int) and not isinstance(v, bool)


def take_name_ok(n): return isinstance(n, str) and bool(n) and all(c in SAFE for c in n)


def check(ph, frame_range=None, cuts=None):
    """返回 (错误, 警告)。cuts：镜头硬切帧；换段不在硬切上只警告"""
    if not ph: return [], []
    E, W = [], []
    if not isinstance(ph, dict): return ["[physics] 必须是表"], []
    if not take_name_ok(ph.get("main_take", "main")): E.append("physics.main_take 只能用英文、数字、_ 和 -")
    acts = ph.get("actors") or []
    if not isinstance(acts, list) or not acts: return E + ["[physics] 至少要一个 [[physics.actors]]"], W
    seen, baked = set(), set()
    for i, a in enumerate(acts):
        w = f"physics.actors[{i}]"
        if not isinstance(a, dict): E.append(f"{w} 必须是表"); continue
        for k in ("label", "animation", "baked"):
            if not isinstance(a.get(k), str) or not a[k]: E.append(f"{w} 缺少 {k}")
        if a.get("label") and a["label"] in seen: E.append(f"{w}.label 重复：{a['label']}")
        seen.add(a.get("label"))
        if a.get("baked") and a["baked"] == a.get("animation"): E.append(f"{w}：baked 不能和 animation 相同（会覆盖原动画）")
        if a.get("baked") and a["baked"] in baked: E.append(f"{w}.baked 重复：{a['baked']}")
        baked.add(a.get("baked"))
        b = a.get("bones")
        if not isinstance(b, list) or not b or not all(isinstance(x, str) and x for x in b): E.append(f"{w}.bones 要写受物理影响的骨骼名前缀，例如 [\"Tail\", \"スカート\"]")
        for s in a.get("strands") or []:
            try: ok = "n" in re.compile(s).groupindex
            except (re.error, TypeError): ok = False
            if not ok: E.append(f"{w}.strands 里的 {s!r} 不是带 (?P<n>\\d+) 的正则")
        prev = None
        for j, t in enumerate(a.get("takes") or []):
            n = f"{w}.takes[{j}]"
            if not isinstance(t, dict) or not _int(t.get("start")) or not _int(t.get("end")) or t["end"] <= t["start"]:
                E.append(f"{n} 需要整数 start < end（end 不包含）"); continue
            if not take_name_ok(t.get("take")): E.append(f"{n}.take 只能用英文、数字、_ 和 -")
            if prev is not None and t["start"] < prev: E.append(f"{n} 和前一段重叠或没有按顺序写")
            prev = t["end"]
            if frame_range and not (frame_range[0] <= t["start"] and t["end"] <= frame_range[1]): E.append(f"{n} [{t['start']}, {t['end']}) 超出 timing.frame_range {list(frame_range)}")
            if cuts is not None:
                off = [f for f in (t["start"], t["end"]) if f not in cuts and not (frame_range and f in (frame_range[0], frame_range[1]))]
                if off: W.append(f"{n}：{off} 不是镜头硬切帧，头发会在画面里跳一下")
    for k, v in (ph.get("limbs") or {}).items():
        if not isinstance(v, list) or len(v) != 2 or not all(isinstance(x, str) and x for x in v): E.append(f"physics.limbs.{k} 要写两根骨骼名，例如 [\"ひじ_L\", \"手首_L\"]")
    return E, W


def pieces(frame_range, main, takes):
    """[(start, end, take 名)]，覆盖整个 frame_range、不重叠"""
    out, at = [], frame_range[0]
    for t in takes or []:
        if t["start"] > at: out.append((at, t["start"], main))
        out.append((t["start"], t["end"], t["take"])); at = t["end"]
    if at < frame_range[1]: out.append((at, frame_range[1], main))
    return out


def baked_assets(actor, main):
    """{take 名: 动画资产路径}。主 take 用 baked 本身，其余加后缀"""
    out = {main: actor["baked"]}
    for t in actor.get("takes") or []:
        if t["take"] not in out: out[t["take"]] = f"{actor['baked']}_{t['take'].replace('-', '_')}"
    return out


def is_free(name, prefixes): return any(name.startswith(p) for p in prefixes)
