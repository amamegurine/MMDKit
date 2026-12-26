# tools/classify_ue_log.py — 离线给 UE 日志里的 PSO / 着色器行分类（首次预览提示 / 可恢复回退 / 真正失败）
#   python tools/classify_ue_log.py <日志文件>
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mmdkit.shader_log import classify_log, ADVICE   # noqa: E402

if len(sys.argv) != 2:
    sys.exit("用法：python tools/classify_ue_log.py <UE 日志文件>")
with open(sys.argv[1], encoding="utf-8", errors="replace") as fh:
    res = classify_log(fh.read().splitlines())
for cat in ("failure", "fallback", "first_preview"):
    if cat in res:
        n, samples = res[cat]
        print(f"[{cat}] {n} 条 — {ADVICE[cat]}")
        for s_ in samples:
            print("    ", s_)
if not res:
    print("没有 PSO / 着色器相关行")
