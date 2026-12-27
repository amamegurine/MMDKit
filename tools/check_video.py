# tools/check_video.py — 合成好的视频和渲染图片对一遍：张数、画面错位、坏帧、黑帧、声音对不对得上
#
# 用法：
#   py -X utf8 tools/check_video.py <project.toml> <视频.mp4> [--dir 图片文件夹] [--audio 文件] [--samples 150]
# 只读。需要 ffmpeg 和 ffprobe。加了字幕、调色也能查：比的是「和哪一张原图最像」，不要求完全相同。
# 片尾比图片序列多出来的部分不比画面，只查能不能解码。
# 退出码：0 = 没问题；1 = 有问题；2 = 用法或数据错误。
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from operator import mul

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mmdkit.config.loader import load_project      # noqa: E402
from check_takes import parse_args                  # noqa: E402
from finish_frames import find_folder, ranges, sequences      # noqa: E402

W, H = 64, 36
RATE = 2000             # 比对声音用的采样率：每格 0.5 毫秒
LATE_MS = 8.0           # 声音偏差超过这个值就报（60 帧的半帧）


def run(cmd):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return r.stdout, r.stderr.decode("utf-8", "replace").strip()


def probe(path):
    out, err = run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path])
    try: ss = json.loads(out)["streams"]
    except (ValueError, KeyError): raise ValueError(f"ffprobe 读不了 {path}：{err}")
    pick = lambda kind: next((s for s in ss if s.get("codec_type") == kind), None)
    return pick("video"), pick("audio")


def gray(args):
    return run(["ffmpeg", "-v", "error", *args, "-map", "0:v:0", "-vf", f"scale={W}:{H}:flags=area,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-"])


def difference(a, b):
    """先去掉整体亮度差：视频和图片转灰度的算法不同，会差几级，画面变亮变暗时会认错相邻的张"""
    k = round((sum(a) - sum(b)) / len(a)); return sum(abs(x - y - k) for x, y in zip(a, b)) / len(a)


def uncovered(a, b):
    """只看差得最少的六成：刚跳出来的大字会盖住一部分画面，不能让它影响判断"""
    d = [x - y for x, y in zip(a, b)]; k = sorted(d)[len(d) // 2]; n = max(1, len(d) * 6 // 10)
    return sum(sorted(abs(x - k) for x in d)[:n]) / n


def best_shift(shrunk, picture, k, reach=2):
    """这张原图和视频第 k 张附近哪一张最像。返回 (偏移, 和第 k 张的差, 最小的差)"""
    d = {s: difference(shrunk[k + s], picture) for s in range(-reach, reach + 1) if 0 <= k + s < len(shrunk)}
    s = min(d, key=lambda x: (d[x], abs(x)))
    if s and uncovered(shrunk[k + s], picture) > uncovered(shrunk[k], picture) - .05: s = 0
    return s, d[0], d[s]


def judge(rows, clear=.4):
    """rows = [(张, 偏移, 差, 最小差)]。返回 (整体错开几张或 None, 单独对不上的张)。差别小于 clear 的（画面几乎不动）分不出来，不算"""
    off = [(f, s) for f, s, d0, d in rows if s and d < d0 - clear]
    if not off: return None, []
    top = max({s for _, s in off}, key=lambda x: sum(1 for _, s in off if s == x))
    n = sum(1 for _, s in off if s == top); still = sum(1 for _, s, d0, d in rows if s == 0 and d0 > clear)
    return (top, []) if n >= 5 and n > still / 4 else (None, [f for f, _ in off])


def stuck(shrunk, still=.15, moving=.8):
    """整片找重复的画面：第 k 张和前一张一样，但再往前、往后都在动。返回 [k]，还要拿原图确认"""
    d = [0.0] + [difference(a, b) for a, b in zip(shrunk, shrunk[1:])]
    return [k for k in range(2, len(d) - 1) if d[k] < still and d[k - 1] > moving and d[k + 1] > moving]


def sound(path):
    out, err = run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"])
    if not out: raise ValueError(f"读不到声音：{path} {err}")
    return memoryview(out[:len(out) // 2 * 2]).cast("h")


def lag(ref, got, ref_at, got_at, seconds=4, reach_ms=250):
    """ref 里 ref_at 秒处的一段应该出现在 got 的 got_at 秒处；返回实际晚了多少毫秒（负数 = 早）。太安静或超出范围时返回 None"""
    n, m, i, j = seconds * RATE, reach_ms * RATE // 1000, round(ref_at * RATE), round(got_at * RATE)
    if i < 0 or i + n > len(ref) or j < m or j + n + m > len(got): return None
    x, y = ref[i:i + n].tolist(), got[j - m:j + n + m].tolist()
    if sum(map(abs, x)) / n < 50: return None
    return (max(range(2 * m + 1), key=lambda k: sum(map(mul, x, y[k:k + n]))) - m) * 1000 / RATE


def main(argv):
    try:
        pos, opt = parse_args(argv, {"--dir": None, "--audio": None, "--samples": "150"})
        if len(pos) != 2: raise ValueError("需要项目配置和视频文件")
        samples = max(10, int(opt["--samples"]))
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/check_video.py <project.toml> <视频.mp4> [--dir 图片文件夹] [--audio 文件] [--samples 150]"); return 2
    cfg = load_project(pos[0]); video = pos[1]; bad = 0
    fps = cfg.get("render.output_fps", None, "style") or cfg.require("timing.fps")
    found = find_folder(opt["--dir"] or cfg.require("paths.output_dir"))
    if len(found) != 1: print(f"找到 {len(found)} 个图片文件夹（应为 1）：用 --dir 指定"); return 2
    seqs = sequences(found[0]); pics = sorted(seqs[max(seqs, key=lambda p: len(seqs[p]))])
    try:
        v, a = probe(video); num, den = map(int, v["r_frame_rate"].split("/")); print(f"{video}：{v['width']}x{v['height']}，{num / den:g} fps，{v.get('nb_frames', '?')} 张，{float(v.get('duration', 0)):.3f} 秒")
        if abs(num / den - fps) > .01: print(f"✘ 帧率 {num / den:g}，应为 {fps:g}"); bad += 1
        raw, err = gray(["-i", video]); shrunk = [raw[i:i + W * H] for i in range(0, len(raw) - W * H + 1, W * H)]
        if err: print(f"✘ 解码有错误：{err.splitlines()[0]}"); bad += 1
        if len(shrunk) < len(pics): print(f"✘ 视频只有 {len(shrunk)} 张，图片有 {len(pics)} 张"); bad += 1
        elif len(shrunk) > len(pics): print(f"视频比图片多 {len(shrunk) - len(pics)} 张（片尾？），多出的部分不比画面")
        n = min(len(shrunk), len(pics)); todo = sorted({round(i * (n - 1) / (samples - 1)) for i in range(samples)}) if n else []
        def picture(k): return gray(["-threads", "1", "-i", os.path.join(found[0], pics[k][2])])
        def one(k):
            p, e = picture(k); return (k, *best_shift(shrunk, p, k)) if len(p) == W * H else (k, None, e, 0)
        with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as ex: rows = list(ex.map(one, todo))
        broken = [k for k, s, _, _ in rows if s is None]; rows = [r for r in rows if r[1] is not None]
        if broken: print(f"✘ 原图读不了：第 {ranges(broken)} 张"); bad += 1
        shift, odd = judge(rows)
        if shift is not None: print(f"✘ 画面整体{'晚' if shift > 0 else '早'}了 {abs(shift)} 张"); bad += 1
        elif odd: print(f"⚠ 抽查 {len(rows)} 张，这几张和旁边的原图更像：{ranges(odd)}。可能是字幕或特效盖住了画面，看一眼")
        elif rows: print(f"画面：抽查 {len(rows)} 张，都对得上（差得最多的是第 {max(rows, key=lambda r: r[2])[0]} 张）")
        twice = [k for k in stuck(shrunk[:n]) if difference(picture(k - 1)[0], picture(k)[0]) > .6]
        if twice: print(f"✘ 画面重复了前一张（原图不一样）：第 {ranges(twice)} 张"); bad += 1
        dark = [k for k, p in enumerate(shrunk[:n]) if sum(p) / len(p) < 4]
        if dark: print(f"⚠ 几乎全黑的画面 {len(dark)} 张：{ranges(dark)}（是有意的就不用管）")
        src = opt["--audio"] or cfg.get("paths.audio") or None
        if not src: print("没有写音频文件，不查声音")
        elif a is None: print("✘ 视频里没有声音"); bad += 1
        else:
            gap = (float(a.get("start_time", 0)) - float(v.get("start_time", 0))) * 1000      # 声音和画面不是同时开始的，也算进偏差
            want = (cfg.get("timing.audio_offset_frames", 0) or 0) / cfg.require("timing.fps"); ref, y, got = sound(src), sound(video), []
            for part in (.1, .3, .5, .7, .9):
                at = n / fps * part; d = lag(ref, y, at - want, at)
                if d is not None: got.append((at, d + gap))
            if not got: print("⚠ 声音太短或太安静，没有比出来")
            for at, d in got:
                if abs(d) > LATE_MS: print(f"✘ {at:.0f} 秒处声音比画面{'晚' if d > 0 else '早'} {abs(d):.1f} 毫秒"); bad += 1
            if got and all(abs(d) <= LATE_MS for _, d in got): print(f"声音：比了 {len(got)} 处，最大偏差 {max(abs(d) for _, d in got):.1f} 毫秒")
    except (ValueError, OSError) as e:
        print(e); return 2
    print("没有发现问题" if not bad else f"发现 {bad} 个问题"); return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
