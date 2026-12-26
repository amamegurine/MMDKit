# mmdkit/charcheck.py — 角色导入检查的规则（纯 Python，离线可测）
#
# 回答一个问题：「这个角色（FBX 或已导入 UE 的资产）能不能直接交给 MMDKit 的各个步骤用」。
# 不关心 FBX 是怎么做出来的（MMD 导出、Blender、别的软件都可以）；只检查结果满足什么。
# 数据来源有两个：离线读 FBX（mmdkit/fbxinfo.py），或 UE 里读已导入的资产（mmdkit/ue/character.py）。
# 两边都把数据整理成普通 list / dict 后调用这里的函数，规则只有一份。
# 严重问题 → report.error（会让流程失败）；可疑 → report.warn；说明 → report.info。
from .naming import map_slots

DEFAULTS = dict(fbx="", require_morphs=False, short_animation="warn")
SHORT_ANIMATION = ("warn", "error")
UNKNOWN_OK = ("fbx", "require_morphs", "short_animation")


def options(raw):
    """[character_import] → (选项 dict, 错误列表)。没写的项用默认值；写错的项给错误。"""
    raw = raw or {}
    errs = []
    if not isinstance(raw, dict):
        return dict(DEFAULTS), ["character_import 必须是表（[character_import]）"]
    o = dict(DEFAULTS)
    for k, v in raw.items():
        if k not in UNKNOWN_OK:
            errs.append(f"character_import.{k} 不认识（可用：{', '.join(UNKNOWN_OK)}）")
        else:
            o[k] = v
    if not isinstance(o["fbx"], str):
        errs.append("character_import.fbx 必须是路径字符串")
    if not isinstance(o["require_morphs"], bool):
        errs.append("character_import.require_morphs 必须是 true / false")
    if o["short_animation"] not in SHORT_ANIMATION:
        errs.append(f"character_import.short_animation = {o['short_animation']!r} 不合法（可选 {list(SHORT_ANIMATION)}）")
    return o, errs


# ---------- 骨骼 ----------
def candidate_groups(v):
    """[bones] 里一项 → 候选组列表。'頭' → [['頭']]；['a','b'] → [['a','b']]；[['a','b'],['c','d']] 原样"""
    if v is None or v == "" or v == []:
        return []
    if isinstance(v, str):
        return [[v]]
    if all(isinstance(x, str) for x in v):
        return [list(v)]
    return [x if isinstance(x, list) else [x] for x in v]


def ue_style(name):
    """观察到的 UE 导入改名：Blender 的 '足.L' 在 UE 5.8 里成为 '足_L'（只改 '.'）。
    这是观察结果，不是 UE 文档保证；离线检查两种写法都接受并提示，UE 里的 character 步骤读真实骨骼名。"""
    return name.replace(".", "_")


def check_bones(names, bones_cfg, report, what="FBX"):
    """names: 骨骼名列表；bones_cfg: 项目 [bones]。每个角色（头/颈/眼/足/指…）至少要有一组候选完全存在。
    返回 {角色: 命中的候选组}"""
    names = list(names)
    raw, mapped = set(names), {ue_style(n) for n in names}
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        report.error_many(f"{what} 里有重名的骨骼", dup, "重名骨骼导入 UE 后会被改名或合并，动画会错位")
    found = {}
    for role, v in (bones_cfg or {}).items():
        groups = candidate_groups(v)
        if not groups:
            continue
        hit = None
        for g in groups:
            if all(b in raw for b in g):
                hit = (g, "原名"); break
            if all(b in mapped for b in g):
                hit = (g, "'.' 换成 '_' 后"); break
        if hit is None:
            report.error(f"[bones].{role}：候选 {groups} 在 {what} 里一组都找不到")
        else:
            found[role] = hit[0]
            if hit[1] != "原名":
                report.warn(f"[bones].{role} = {hit[0]} 只有在{hit[1]}才对得上：UE 导入后的骨骼名请用 `ue_run.py <配置> character` 核对")
    if not found and bones_cfg:
        report.info(f"  {what} 骨骼示例：{names[:8]}")
    return found


def leaf_bone_hint(names, report):
    ends = [n for n in names if n.endswith("_end")]
    if ends:
        report.warn(f"有 {len(ends)} 根骨骼名以 _end 结尾（例：{ends[:3]}）：可能是导出时勾选了「添加末端骨骼」"
                    "（启发式判断，不是确定结论）；多出的骨骼会进入 UE 骨架")


# ---------- 动画 ----------
def check_animation_length(anim_s, fps, seq_frames, hold_last_frame, opts, report, what="动画"):
    """anim_s: 动画秒数；fps: 项目帧率；seq_frames: 序列帧数 = frame_range[1] - frame_range[0]"""
    if anim_s is None or not fps or not seq_frames:
        return
    anim_frames = int(round(anim_s * fps))
    report.info(f"{what}：{anim_s:.3f} 秒 ≈ {anim_frames} 帧（项目 {fps} fps）；序列 {seq_frames} 帧")
    short = seq_frames - anim_frames                         # 与 camera.setup_animation 一致：动画占 L = round(秒数 × fps) 帧
    if short > 0:
        sev = report.error if opts.get("short_animation") == "error" else report.warn
        tail = ("camera 步骤会在动画播完后定格在最后一帧（camera.hold_last_frame = true）" if hold_last_frame
                else "camera.hold_last_frame = false：动画播完后角色不再有动画，后段会回到默认姿势")
        sev(f"{what}比序列短约 {short} 帧（{short / fps:.2f} 秒）：{tail}")
    elif short < 0:
        report.info(f"{what}比序列长约 {-short} 帧：多出的部分不会被用到")


def check_fps(fbx_fps, fps, report):
    if fbx_fps and fps and abs(float(fbx_fps) - float(fps)) > 1e-6:
        report.warn(f"FBX 帧率 {fbx_fps:g} fps ≠ 项目 timing.fps {fps}：UE 按时间播放，帧率不同会重采样；"
                    "骨骼采样/对焦的结果会随之变化，建议导出时用项目帧率")


# ---------- Morph ----------
def check_morphs(count, opts, report, what="FBX"):
    if count:
        report.info(f"{what} 有 {count} 个 Morph Target（Shape Key）")
    elif opts.get("require_morphs"):
        report.error(f"{what} 没有 Morph Target，但 character_import.require_morphs = true："
                     "表情 Morph 不会出现在 UE 里（导出时要带 Shape Key；骨骼表情不受影响）")
    else:
        report.info(f"{what} 没有 Morph Target：表情动作里的 Morph 帧不会生效，只有骨骼动作有效"
                    "（项目靠 Morph 做表情时，把 character_import.require_morphs 设为 true 让它报错）")


# ---------- 材质槽 ----------
def check_slots(slot_names, pmx_names, report, slot_order_fallback=False, what="FBX"):
    """slot_names: 槽名/材质名；pmx_names: PMX 材质名列表（按 PMX 顺序）。与 materials 步骤用同一套对应规则"""
    slot_names = list(slot_names)
    d = {}
    for n in slot_names:
        d.setdefault(n, 0); d[n] += 1
    dup = sorted(n for n, c in d.items() if c > 1)
    if dup:
        report.warn(f"{what} 里有重名的材质（{dup[:3]}…）：UE 里会按顺序对应 PMX 的同名材质，请目视核对")
    suffix = [n for n in slot_names if len(n) > 4 and n[-4] in "._" and n[-3:].isdigit()]
    if suffix:
        report.info(f"{what} 有 {len(suffix)} 个材质名带 .001 式后缀（例：{suffix[:2]}）：对应时会去掉后缀")
    if not pmx_names:
        report.info("没有 PMX 材质名可对照，跳过材质槽对应检查")
        return None
    mapping = map_slots(slot_names, [(n, i) for i, n in enumerate(pmx_names)])
    if len(slot_names) != len(pmx_names):
        report.warn(f"{what} 材质 {len(slot_names)} 个，PMX 材质 {len(pmx_names)} 个：数量不同（导出时合并/拆分了材质？）")
    miss = [slot_names[i] for i in range(len(slot_names)) if i not in mapping]
    if miss:
        if slot_order_fallback and len(slot_names) == len(pmx_names):
            report.warn(f"{what} 材质名只对上 {len(mapping)}/{len(slot_names)}；ue.slot_order_fallback = true，materials 步骤会按顺序补齐")
        else:
            report.error_many(f"{what} 的材质名对不上 PMX 材质名（materials 步骤会失败）", miss,
                              "确认顺序无误时可设 ue.slot_order_fallback = true")
    else:
        report.info(f"{what} 的 {len(slot_names)} 个材质全部对上 PMX 材质")
    return mapping


# ---------- 整个 FBX ----------
def check_fbx(info, report, *, fps=None, seq_frames=None, bones_cfg=None, opts=None, pmx_names=None,
              hold_last_frame=True, slot_order_fallback=False, expect_animation=True):
    """info: fbxinfo.read_fbx() 的结果"""
    opts = opts or dict(DEFAULTS)
    report.info(f"FBX {info['path']}：版本 {info['version']}，导出者 {info['creator']}，{info['size'] / 1e6:.1f} MB")
    ax = lambda a, s: f"{'+' if (s or 1) > 0 else '-'}{a}"
    report.info(f"  坐标：上 {ax(info['up_axis'], info['up_sign'])}，前 {ax(info['front_axis'], info['front_sign'])}，"
                f"单位系数 {info['unit_scale']}，帧率 {info['fps']}（TimeMode {info['time_mode']}）")
    report.info(f"  骨骼 {len(info['bones'])}，网格 {len(info['meshes'])}，材质 {len(info['materials'])}，"
                f"几何 {info['geometry']}，变形器 {info['deformers']}")
    if not info["bones"]:
        report.error("FBX 里没有骨骼（LimbNode）：不是骨骼网格体/没有带骨架导出")
    if info["meshes"] and not info["deformers"]["Skin"]:
        report.error("FBX 有网格但没有蒙皮（Skin 变形器）：导入后网格不会跟着骨骼动")
    check_bones(info["bones"], bones_cfg, report, "FBX")
    leaf_bone_hint(info["bones"], report)
    check_fps(info["fps"], fps, report)
    check_morphs(info["geometry"]["shape"], opts, report, "FBX")
    if not info["anim_stacks"]:
        (report.error if expect_animation else report.info)("FBX 里没有动画（AnimationStack）")
    else:
        if len(info["anim_stacks"]) > 1:
            report.warn(f"FBX 有 {len(info['anim_stacks'])} 段动画（Take）：UE 会按导入设置取其中之一，建议只导出一段")
        st = info["anim_stacks"][0]
        report.info(f"  动画 {st['name']!r}：{st['length_s']:.3f} 秒；曲线节点 {info['curve_nodes']}，曲线 {info['curves']}")
        if not info["curve_nodes"]:
            report.error("动画里没有曲线：烘焙/导出时没有写出骨骼关键帧（物理/约束要先烘焙成关键帧）")
        check_animation_length(st["length_s"], fps, seq_frames, hold_last_frame, opts, report, "FBX 动画")
    check_slots(info["materials"], pmx_names, report, slot_order_fallback, "FBX")
