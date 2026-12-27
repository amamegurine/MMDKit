# mmdkit/particles.py — Niagara 粒子：发梢裙摆洒光点、定点闪光、散落消失（纯 Python，离线可测）
#
#   [[particles]]                              # 一组粒子一段；不写 = 没有粒子，画面和以前完全一样
#   name = "HairSparks"                        # 资产名 NS_<name>，序列里的名字 FX_<name>
#   kind = "shed"                              # shed 从骨骼洒落 / glint 物体表面闪光 / release 开头喷一下再散落
#   actor = "Miku"                             # shed、release：关卡里角色的标签
#   bones = ["^Tail_1[0-9]_", "^Skirt_5_"]     # 骨骼名的正则；不写 = 全部骨骼
#   ranges = [ [240, 360] ]                    # 出现的帧段（止不含）；每段开头重新开始
#   mesh = "/Game/.../SM_Shoe"                 # glint：在哪个静态网格表面闪；location / rotation(滚,俯,偏) / scale 是它在世界里的位置
#
# 其余参数都有默认值，见 DEFAULTS。长度单位厘米，时间单位秒，颜色是线性 RGB。
import re

COMMON = dict(rate=120.0, life=[0.9, 2.2], size=[0.7, 1.8], color=[1.0, 0.72, 0.34], intensity=6.0, spread=4.0, inherit=0.3, speed=14.0,
              curl=40.0, gravity=-18.0, drag=1.4, star=0.0, twinkle=0.4, warmup=0.0, burst=0.0, start=0.0, seed=7)
DEFAULTS = {"shed": {}, "release": dict(rate=500.0, burst=0.5, life=[1.0, 2.6], inherit=0.1, speed=26.0, gravity=-32.0, spread=5.0),
            "glint": dict(rate=12.0, life=[0.35, 0.8], size=[3.0, 8.0], color=[0.72, 0.92, 1.0], spread=0.0, inherit=0.0, speed=0.0, curl=0.0, gravity=0.0, drag=0.0, star=1.0, twinkle=0.0, warmup=1.0)}
WHERE = {"shed": ("actor", "bones"), "release": ("actor", "bones"), "glint": ("mesh", "location", "rotation", "scale")}
PAIRS, TRIPLES = ("life", "size"), ("color", "location", "rotation", "scale")


def _num(v): return isinstance(v, (int, float)) and not isinstance(v, bool)
def _nums(v, n): return isinstance(v, list) and len(v) == n and all(_num(x) for x in v)
def _int(v): return isinstance(v, int) and not isinstance(v, bool)


def resolve(p):
    """补上默认值"""
    return {**COMMON, **DEFAULTS.get(p.get("kind"), {}), "location": [0.0] * 3, "rotation": [0.0] * 3, "scale": [1.0] * 3, **p}


def check(items, frame_range=None, cuts=None):
    """返回 (错误, 警告)"""
    if not items: return [], []
    if not isinstance(items, list): return ["particles 要写成 [[particles]]（可以有多段）"], []
    E, W, seen = [], [], set()
    for i, p in enumerate(items):
        w = f"particles[{i}]"
        if not isinstance(p, dict): E.append(f"{w} 必须是表"); continue
        n, kind = p.get("name"), p.get("kind")
        if not isinstance(n, str) or not re.fullmatch(r"[A-Za-z0-9_]+", n): E.append(f"{w}.name 只能用英文、数字和下划线")
        elif n in seen: E.append(f"{w}.name = {n} 重复")
        seen.add(n)
        if kind not in DEFAULTS: E.append(f"{w}.kind = {kind!r} 不认识（可选 {sorted(DEFAULTS)}）"); continue
        for k in p:
            if k not in COMMON and k not in ("name", "kind", "ranges") + WHERE[kind]: E.append(f"{w}.{k} 不认识，或 {kind} 用不到")
        need = WHERE[kind][0]
        if not isinstance(p.get(need), str) or not p.get(need): E.append(f"{w} 缺 {need}")
        for b in p.get("bones") or []:
            try: re.compile(b)
            except (re.error, TypeError) as e: E.append(f"{w}.bones 里的 {b!r} 不是合法正则：{e}")
        for k, v in p.items():
            if k in PAIRS and (not _nums(v, 2) or v[0] <= 0 or v[1] < v[0]): E.append(f"{w}.{k} 要写成 [小, 大]，都大于 0")
            elif k in TRIPLES and not _nums(v, 3): E.append(f"{w}.{k} 要写成三个数")
            elif k in COMMON and k not in PAIRS + TRIPLES and not _num(v): E.append(f"{w}.{k} 必须是数字")
            elif k in ("rate", "intensity", "burst", "warmup", "start", "drag", "spread") and _num(v) and v < 0: E.append(f"{w}.{k} 不能小于 0")
        if kind != "glint" and p.get("warmup"): E.append(f"{w}.warmup 只能给 glint 用：预热时骨骼还没挂上，光点会全堆在原点；要一开始就有光点，用 start（开头一次洒多少颗）")
        r = p.get("ranges")
        if not isinstance(r, list) or not r: E.append(f"{w} 缺 ranges"); continue
        prev = None
        for j, x in enumerate(r):
            if not (isinstance(x, list) and len(x) == 2 and all(_int(y) for y in x) and x[0] < x[1]): E.append(f"{w}.ranges[{j}] 要写成 [起, 止]，止大于起"); continue
            if frame_range and (x[0] < frame_range[0] or x[1] > frame_range[1]): E.append(f"{w}.ranges[{j}] 超出 timing.frame_range")
            if prev is not None and x[0] < prev: E.append(f"{w}.ranges[{j}] 和前一段重叠或没有递增")
            if cuts is not None and frame_range and x[1] != frame_range[1] and x[1] not in cuts: W.append(f"{w}.ranges[{j}] 在第 {x[1]} 帧结束，不是镜头硬切帧：粒子会在画面里突然消失")
            prev = x[1]
        q = resolve(p); total = q["rate"] * (min(q["burst"], q["life"][1]) if q["burst"] else q["life"][1])
        if total > 5000: W.append(f"{w} 同时大约有 {int(total)} 颗粒子，用 CPU 算会很慢")
    return E, W


def pick_bones(names, patterns):
    """按正则挑骨骼，保持原来的顺序；没有正则 = 全部"""
    rs = [re.compile(x) for x in patterns or []]
    return [n for n in names if not rs or any(r.search(n) for r in rs)]


def expressions(q):
    """各个模块里要写的 HLSL 表达式。全部只依赖粒子自己的属性，同一帧重渲结果一样"""
    s, t = q["spread"], q["twinkle"]
    out = "saturate((Particles.NormalizedAge-0.45)*1.818)"                                    # CPU 虚拟机没有 smoothstep（UE 5.8 实测编译报错）
    fade = f"saturate(Particles.NormalizedAge*12.0)*(1.0-{out}*{out})"
    if q["kind"] == "glint": fade = "1.0"                      # 亮起和熄灭在材质里做
    if t > 0: fade += f"*({1 - t:.3f}+{t:.3f}*(0.5+0.5*sin(Particles.Age*11.0+Particles.MaterialRandom*40.0)))"
    rate = f"(Emitter.Age<{q['burst']:.3f}?{q['rate']:.1f}:0.0)" if q["burst"] else f"{q['rate']:.1f}"
    if q["start"]: rate = f"({rate}+(Emitter.Age<0.05?{q['start'] / 0.05:.1f}:0.0))"
    return dict(offset=f"(rand(float3(1.0,1.0,1.0))-0.5)*{2 * s:.3f}", fade=f"float3(1.0,1.0,1.0)*({fade})", rate=rate)
