# tools/watch_render.py — 盯着渲染：报进度和剩余时间；卡住、出坏图、磁盘快满时停下来说明原因
#
# 用法：
#   py -X utf8 tools/watch_render.py <project.toml> [--dir 文件夹] [--every 60] [--stall 5] [--free 5]
#     --every 每隔多少秒报一次；--stall 多少分钟没有新图算卡住；--free 磁盘剩多少 GB 时报警
# 只看，不会停掉渲染。开始时图片已经齐了，就当成上次渲染留下的，只数之后重新写的。
# 退出码：0 = 渲完了；1 = 卡住、坏图或磁盘快满；2 = 用法错误。
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mmdkit.config.loader import load_project      # noqa: E402
from check_takes import parse_args                  # noqa: E402
from finish_frames import broken_png, find_folder, sequences      # noqa: E402


def pictures(base, since=0.0):
    """[(修改时间, 路径)]，按写出的先后；base 还没有图片时是空的"""
    found = find_folder(base)
    if len(found) != 1: return []
    seqs = sequences(found[0]); out = []
    for _, _, n in seqs[max(seqs, key=lambda p: len(seqs[p]))]:
        p = os.path.join(found[0], n)
        try: t = os.path.getmtime(p)
        except OSError: continue
        if t > since: out.append((t, p))
    return sorted(out)


def left_text(done, goal, seconds):
    """按最近的速度估剩余时间"""
    if done <= 0 or seconds <= 0: return "还算不出剩余时间"
    s = seconds / done; m = round((goal - done) * s / 60) if goal > done else 0
    return f"每张 {s:.2f} 秒，还要约 {m // 60} 小时 {m % 60} 分" if m >= 60 else f"每张 {s:.2f} 秒，还要约 {m} 分钟"


def main(argv, sleep=time.sleep, now=time.time):
    try:
        pos, opt = parse_args(argv, {"--dir": None, "--every": "60", "--stall": "5", "--free": "5"})
        if len(pos) != 1: raise ValueError("需要一个项目配置")
        every, stall, need = float(opt["--every"]), float(opt["--stall"]) * 60, float(opt["--free"])
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/watch_render.py <project.toml> [--dir 文件夹] [--every 60] [--stall 5] [--free 5]"); return 2
    cfg = load_project(pos[0]); base = opt["--dir"] or cfg.require("paths.output_dir"); fps = cfg.require("timing.fps"); a, b = cfg.require("timing.frame_range")
    goal = round((b - a) * (cfg.get("render.output_fps", fps, "style") or fps) / fps); t0 = now(); since = 0.0
    if len(pictures(base)) >= goal: since = t0; print(f"{base} 里已有 {goal} 张，当作上次留下的，只数重新写的")
    first = len(pictures(base, since)); last, moved, seen, said = first, t0, set(), -1e18
    disk = os.path.abspath(base)
    while not os.path.isdir(disk) and os.path.dirname(disk) != disk: disk = os.path.dirname(disk)
    while True:
        ps = pictures(base, since); n = len(ps); t = now()
        if n != last: last, moved = n, t
        for _, p in ps if n >= goal else ps[:-2]:                       # 最后两张可能还没写完
            if p in seen: continue
            seen.add(p)
            if broken_png(p): print(f"✘ 坏图：{p}"); return 1
        free = shutil.disk_usage(disk).free / 2 ** 30
        if n >= goal: print(f"渲完了：{n} 张，磁盘还剩 {free:.0f} GB"); return 0
        if t - said >= every: said = t; print(f"{n} / {goal} 张，{left_text(n - first, goal - first, t - t0)}，磁盘还剩 {free:.0f} GB", flush=True)
        if free < need: print(f"✘ 磁盘只剩 {free:.1f} GB，渲到第 {n} 张"); return 1
        if t - moved > stall: print(f"✘ {stall / 60:g} 分钟没有新图片，停在第 {n} 张"); return 1
        sleep(min(5.0, every))


if __name__ == "__main__":
    try: sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt: sys.exit(130)
