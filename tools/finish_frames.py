# tools/finish_frames.py — 检查渲染出的图片序列，打印合成视频的 ffmpeg 命令（自己不运行 ffmpeg）
#
# 用法：
#   py -X utf8 tools/finish_frames.py <project.toml> [--dir 文件夹] [--audio 文件] [--out 文件.mp4]
# 图片序列：paths.output_dir 下的主通道文件夹 FinalImage*（也可以用 --dir 直接指向它）。
# 检查：缺号、空文件或截断的 PNG、张数是否等于 frame_range 长度 × output_fps / fps
#       （output_fps = 风格 render.output_fps，默认 timing.fps）。
# 音频偏移 timing.audio_offset_frames（序列帧）：正数 = 音频推迟，负数 = 剪掉音频开头。
# 打印的命令用于 PowerShell。退出码：0 = 正常；1 = 缺帧或坏帧；2 = 用法或数据错误。
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mmdkit.config.loader import load_project      # noqa: E402
from check_takes import parse_args                  # noqa: E402

PNG_HEAD = b"\x89PNG\r\n\x1a\n"
PNG_TAIL = b"\0\0\0\0IEND\xaeB`\x82"
_NAME = re.compile(r"(.*?)(\d+)\.png", re.IGNORECASE)


def sequences(folder):
    """{前缀: [(帧号, 数字串, 文件名)]}"""
    out = {}
    if os.path.isdir(folder):
        for n in os.listdir(folder):
            m = _NAME.fullmatch(n)
            if m: out.setdefault(m[1], []).append((int(m[2]), m[2], n))
    return out


def find_folder(base):
    """base 本身有图片就用它，否则找 FinalImage 或以它开头的子文件夹；返回候选列表"""
    if sequences(base):
        return [base]
    if not os.path.isdir(base):
        return []
    found = [os.path.join(base, n) for n in sorted(os.listdir(base), key=lambda n: (n != "FinalImage", n))
             if n.startswith("FinalImage") and sequences(os.path.join(base, n))]
    return found[:1] if found and os.path.basename(found[0]) == "FinalImage" else found


def broken_png(path):
    size = os.path.getsize(path)
    if size < len(PNG_HEAD) + len(PNG_TAIL):
        return True
    with open(path, "rb") as fh:
        head = fh.read(len(PNG_HEAD))
        fh.seek(-len(PNG_TAIL), os.SEEK_END)
        return head != PNG_HEAD or fh.read() != PNG_TAIL


def ranges(nums):
    out = []
    for n in nums:
        if out and n == out[-1][1] + 1: out[-1][1] = n
        else: out.append([n, n])
    return "，".join(str(a) if a == b else f"{a}～{b}" for a, b in out[:10]) + (" …" if len(out) > 10 else "")


def ps_quote(s):
    """PowerShell 单引号字符串（弯引号也算引号，要成对写）"""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", s) + "'"


def command(folder, prefix, width, start, fps, audio, offset_s, out):
    pattern = os.path.join(folder, prefix).replace("%", "%%") + f"%0{width}d.png"
    cmd = ["ffmpeg", "-framerate", f"{fps:g}", "-start_number", str(start), "-i", ps_quote(pattern)]
    if audio:
        if offset_s < 0: cmd += ["-ss", f"{-offset_s:.6f}"]
        cmd += ["-i", ps_quote(audio), "-map", "0:v:0", "-map", "1:a:0"]
        if offset_s > 0: cmd += ["-af", ps_quote(f"adelay={offset_s * 1000:.3f}:all=1")]
    cmd += ["-vf", ps_quote("scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
                            "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"),
            "-c:v", "libx264", "-crf", "16", "-preset", "slow", "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    if audio: cmd += ["-c:a", "aac", "-b:a", "320k", "-shortest"]
    cmd += ["-movflags", "+faststart", ps_quote(out)]
    return " ".join(cmd)


def main(argv):
    try:
        pos, opt = parse_args(argv, {"--dir": None, "--audio": None, "--out": None})
        if len(pos) != 1:
            raise ValueError("需要一个项目配置")
    except ValueError as e:
        print(f"用法错误：{e}\n用法：py -X utf8 tools/finish_frames.py <project.toml> [--dir 文件夹] [--audio 文件] [--out 文件.mp4]")
        return 2
    cfg = load_project(pos[0])
    base = opt["--dir"] or cfg.require("paths.output_dir")
    fps = cfg.require("timing.fps"); a, b = cfg.require("timing.frame_range")
    out_fps = cfg.get("render.output_fps", fps, "style") or fps
    found = find_folder(base)
    if not found:
        print(f"{base} 里没有图片序列（要找 FinalImage* 文件夹里的 PNG）"); return 1
    if len(found) > 1:
        print(f"有多个主通道文件夹，用 --dir 指定一个：{found}"); return 2
    folder = os.path.abspath(found[0])
    seqs = sequences(folder)
    prefix = max(seqs, key=lambda p: len(seqs[p]))
    frames = sorted(seqs[prefix])
    nums = [n for n, _, _ in frames]
    start, last = nums[0], nums[-1]
    width = min(len(d) for _, d, _ in frames)
    want = round((b - a) * out_fps / fps)
    have = set(nums)
    missing = [n for n in range(start, last + 1) if n not in have]
    bad = [n for n, _, f in frames if broken_png(os.path.join(folder, f))]
    print(f"{folder}：第 {start}～{last} 帧，共 {len(nums)} 张；应有 {want} 张（{out_fps:g} fps）")
    failed = False
    if len(seqs) > 1:
        print(f"注意：文件夹里还有别的命名的图片，只用前缀 '{prefix}' 的这组")
    if missing:
        print(f"缺号 {len(missing)} 帧：{ranges(missing)}"); failed = True
    if len(nums) < want:
        print(f"比应有的少 {want - len(nums)} 张"); failed = True
    elif len(nums) > want:
        print(f"注意：比应有的多 {len(nums) - want} 张（上次渲染留下的？）")
    if bad:
        print(f"损坏（空文件或截断）{len(bad)} 帧：{ranges(bad)}"); failed = True
    audio = opt["--audio"] or cfg.get("paths.audio") or None
    if audio:
        audio = os.path.abspath(audio)
        if not os.path.isfile(audio):
            print(f"找不到音频文件：{audio}"); return 2
    else:
        print("没有音频，只合成画面")
    name = cfg.get("project.name") or "output"
    out = os.path.abspath(opt["--out"] or os.path.join(cfg.get("paths.output_dir") or folder, name + ".mp4"))
    offset_s = (cfg.get("timing.audio_offset_frames", 0) or 0) / fps
    if failed:
        print("先补齐缺帧和坏帧再合成。下面的命令仅供参考：")
    elif audio:
        print("在 PowerShell 里运行下面的命令（-shortest：音频比画面短时，画面会被一起截短）：")
    else:
        print("在 PowerShell 里运行下面的命令：")
    print(command(folder, prefix, width, start, out_fps, audio, offset_s, out))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
