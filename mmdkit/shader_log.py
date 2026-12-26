# mmdkit/shader_log.py — UE 日志里 PSO / 着色器相关行的分类（纯 Python）
#   first_preview  首次预览提示：编辑器里第一次看到材质/场景的 PSO 编译卡顿，重复预览通常消失，不影响成片
#   fallback       可恢复回退：光追等 PSO 未就绪时临时用回退，等待后恢复，不是错误
#   failure        真正失败：着色器/材质编译失败（需要处理）
#   vsm_overflow   UE 自己报的「[VSM]一次通过投影最大灯光溢出」（LogRenderer Warning），与 preflight 的 VSM 灯光重叠诊断对照
#   依据：UE 5.8 实测日志；官方文档没有逐条解释这些日志（未找到），
#   所以分类是按文本模式的启发式，规则可在此处补充。
import re

RULES = [
    ("vsm_overflow", re.compile(r"\[VSM\].*(一次通过投影最大灯光溢出|OnePassProjection|one.?pass projection)", re.I)),
    ("failure", re.compile(r"Failed to compile Material|Failed to compile shader|Error: .*shader|error X\d+|Shader compile.*failed|Missing Power Base", re.I)),
    ("fallback", re.compile(r"光线追踪\s*PSO.*回退|ray.?tracing PSO.*(fallback|not ready)|using (the )?fallback", re.I)),
    ("first_preview", re.compile(r"Waited for PSO creation|PSO creation hitches|LogPSOHitching", re.I)),
]
ADVICE = {
    "first_preview": "首次预览提示：编辑器第一次编译 PSO 造成的卡顿，再预览一遍通常消失；不判失败",
    "fallback": "可恢复回退：PSO 未就绪时的临时回退画质，等待编译完成后恢复；渲染前先预览一遍或增加预热帧",
    "failure": "真正失败：着色器/材质编译失败，需要处理",
    "vsm_overflow": "UE 报告 VSM 一次通过投影最大灯光溢出：可能出现阴影瑕疵；对照上面的 VSM 诊断灯列表处理（本工具不改场景）",
}


SELF_TAG = "[MMDKit:"     # 本工具自己的输出（含 VSM 提示文字、PSO 样本行）写进同一份 UE 日志，不能再被分类计数


def classify_line(line):
    if SELF_TAG in line:
        return None
    for cat, rx in RULES:
        if rx.search(line):
            return cat
    return None


def classify_log(lines):
    """返回 {类别: (数量, [前 3 条样本])}。注意：构图过程中的中间状态错误（Failed to compile / Missing Power Base，
    出现在空图或逐节点搭图时）也会被归为 failure——以最终 recompile_material 返回值为准，见 compile_result.py"""
    out = {}
    for ln in lines:
        c = classify_line(ln)
        if c:
            n, samples = out.get(c, (0, []))
            out[c] = (n + 1, samples + [ln.strip()[:200]] if len(samples) < 3 else samples)
    return out


def report_log(lines, report):
    res = classify_log(lines)
    if not res:
        report.info("日志中没有 PSO / 着色器相关行"); return res
    for c in ("failure", "vsm_overflow", "fallback", "first_preview"):
        if c in res:
            n, sm = res[c]
            msg = f"{ADVICE[c]}（{n} 条；样本：{sm[0]}）"
            (report.warn if c in ("failure", "vsm_overflow") else report.info)(msg)
    return res
