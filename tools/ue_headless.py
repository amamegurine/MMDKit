# tools/ue_headless.py — 在后台（没有窗口）启动 UE 跑 ue_run.py 的步骤，跑完自动退出
#
# 用法（普通 Python 3.11+，编辑器外面运行）：
#   python tools/ue_headless.py <project.toml> <步骤> [步骤的选项]
#   python tools/ue_headless.py <project.toml> --job "record --actor=Miku" --job "record --actor=Miku_B"      同时跑几个
#   加 --timeout=20（分钟）；加 --print 只看命令不启动
# 必须在后台跑的步骤：record、stills（要固定步长逐帧播放）。其余步骤在编辑器里或后台跑都可以。
# 会写进工程的步骤（materials / camera / lighting / focus / post / bake / render / go，以及加了 --save 的 physics / shots / cuts / preflight）：
#   工程正开着编辑器时拒绝启动，也不允许几个同时跑。加 --dry-run 就不算写。
# render / go 只排队：要先设 render.save_queue_asset = true，队列存成资产，由人在「影片渲染队列」里载入再点渲染。
#
# 配置（project.toml，可选）：
#   [headless]
#   editor = 'C:\Program Files\Epic Games\UE_5.8'      # 引擎文件夹；不写就用这个默认位置
#   map = "/Game/Stage/L_Show"                          # 要打开的关卡；不写就用工程的默认关卡
#   max_parallel = 3
#   affinity = 0                                        # CPU 掩码，0 = 不限制（混合架构可以只给大核，例如 0xFFFF）
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mmdkit.config.loader import load_project          # noqa: E402

BUILD = {"materials", "camera", "lighting", "focus", "post"}      # 总会写工程的制作步骤（除非 --dry-run）
QUEUE = {"render", "go"}                                          # 只排队，不启动渲染
ALLOWED = {"check", "character", "shots", "particles", "cuts", "physics", "bake", "record", "stills", "preflight"} | BUILD | QUEUE
DRAW = {"stills", "materials", "post", "preflight", "go"}         # 需要显卡画图或编译着色器的步骤；其余用 -nullrhi
# -ExecCmds 里不能有空格和逗号（UE 5.8 实测：脚本路径带空格时，加引号也不执行），所以路径和代码都放在环境变量里
BOOT = "exec(__import__('os').environ['MMDKIT_BOOT'])"
BOOT_CODE = "import os, runpy; runpy.run_path(os.environ['MMDKIT_RUN'], run_name='__main__')"
WRITES = {"bake", "particles"} | BUILD | QUEUE                                  # 不加 --save 也会写工程
SAVES = {"physics", "shots", "cuts", "preflight"}                         # 加了 --save 才写


def find_uproject(cfg):
    p = cfg.require("ue.project")
    if p.lower().endswith(".uproject"): return os.path.abspath(p)
    hits = glob.glob(os.path.join(glob.escape(p), "*.uproject"))
    if len(hits) != 1: raise SystemExit(f"{p} 里有 {len(hits)} 个 .uproject（应为 1）：把 ue.project 写成具体文件")
    return os.path.abspath(hits[0])


def editors_with(uproject):
    """正开着这个工程的编辑器进程号；从项目浏览器打开的编辑器看不出开着哪个工程，也算上。查不到进程列表时返回 None"""
    if os.name != "nt": return []
    cmd = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter \"Name like 'UnrealEditor%'\" | ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    try: r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired): return None
    if r.returncode: return None
    want = re.compile(r"(?<![\w-])" + re.escape(os.path.basename(uproject)), re.I); out = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        pid, _, text = line.partition("|")
        if pid.strip().isdigit() and (want.search(text) or ".uproject" not in text.lower()): out.append(int(pid))
    return out


def job_args(text):
    if isinstance(text, str):
        lex = shlex.shlex(text, posix=True); lex.whitespace_split, lex.escape, lex.commenters = True, "", ""      # 反斜杠是 Windows 路径，不是转义
        text = list(lex)
    a = list(text)
    if not a or a[0] not in ALLOWED: raise SystemExit(f"后台只能跑 {sorted(ALLOWED)}（收到 {a[:1]}）")
    if any("|" in x for x in a): raise SystemExit("选项里不能有 |")
    return a


def command(cfg, uproject, args, work):
    h = cfg.get("headless") or {}; draw = args[0] in DRAW; root = h.get("editor") or r"C:\Program Files\Epic Games\UE_5.8"
    exe = os.path.join(root, "Engine", "Binaries", "Win64", "UnrealEditor.exe" if draw else "UnrealEditor-Cmd.exe")
    if not os.path.isfile(exe): raise SystemExit(f"找不到 {exe}：在 [headless] editor 写引擎文件夹")
    return [exe, uproject] + ([h["map"]] if h.get("map") else []) + ["-ExecCmds=py " + BOOT] + (
        ["-RenderOffscreen"] if draw else ["-nullrhi"]) + ["-unattended", "-nosplash", "-NoSound", "-NoSourceControl", "-UseFixedTimeStep", f"-FPS={cfg.require('timing.fps')}",
        f"-UserDir={work}", f"-abslog={os.path.join(work, 'ue.log')}"] + (["-EnablePlugins=NiagaraToolsets,ToolsetRegistry"] if args[0] == "particles" else []) + list(cfg.get("ue.startup_flags") or [])


def start(cmd, project, args, work, affinity):
    env = dict(os.environ, MMDKIT_ARGS="|".join([project] + args), MMDKIT_HEADLESS="1", MMDKIT_BOOT=BOOT_CODE, MMDKIT_RUN=os.path.join(ROOT, "scripts", "ue_run.py"), MMDKIT_RESULT=os.path.join(work, "result.json"), PYTHONUTF8="1")
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    if affinity and os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetProcessAffinityMask(ctypes.c_void_p(int(p._handle)), ctypes.c_size_t(int(affinity)))
    return p


def particle_errors(text):
    """粒子是存盘后才编译的，出错只写在日志里：挑出不重复的原因"""
    if "LogNiagaraCompiler: Error" not in text: return []
    return sorted(set(re.findall(r"error: ([^\r\n]+)", text))) or ["看日志里的 LogNiagaraCompiler"]


def show(args, work, code, seconds):
    """打印这一项的结果，返回是否成功"""
    print(f"── {' '.join(args)}（{seconds:.0f} 秒）")
    res = os.path.join(work, "result.json")
    if not os.path.isfile(res):
        print(f"  ✘ 没有结果（退出码 {code}）。日志：{os.path.join(work, 'ue.log')}"); return False
    try:
        with open(res, encoding="utf-8") as fh: r = json.load(fh)
    except ValueError as e:
        print(f"  ✘ 结果文件读不了（{e}）。日志：{os.path.join(work, 'ue.log')}"); return False
    if args[0] == "particles":
        with open(os.path.join(work, "ue.log"), encoding="utf-8", errors="replace") as fh: r["items"] += [["error", f"粒子编译失败：{x}"] for x in particle_errors(fh.read())]
    for level, msg in r["items"]: print("  " + {"error": "✘ ", "warn": "⚠ "}.get(level, "") + msg)
    bad = sum(1 for level, _ in r["items"] if level == "error"); print(f"  {'✘ 错误 %d 个' % bad if bad else '完成'}，日志：{os.path.join(work, 'ue.log')}")
    return not bad


def main(argv):
    opts, rest = {"timeout": 20.0, "print": False, "job": []}, []
    it = iter(argv)
    for a in it:
        k, eq, v = a.partition("=")
        if a == "--print": opts["print"] = True
        elif k in ("--timeout", "--job"):
            v = v if eq else next(it, None)
            if not v: raise SystemExit(f"{k} 缺少取值")
            if k == "--job": opts["job"].append(v)
            else: opts["timeout"] = float(v)
        else: rest.append(a)
    if not rest or (len(rest) < 2 and not opts["job"]):
        print("用法：python tools/ue_headless.py <project.toml> <步骤> [选项]，或 --job \"步骤 选项\" 重复几次"); return 2
    project = os.path.abspath(rest[0]).replace("\\", "/"); cfg = load_project(project); jobs = [job_args(j) for j in opts["job"]] + ([job_args(rest[1:])] if len(rest) > 1 else [])
    up = find_uproject(cfg); h = cfg.get("headless") or {}; saving = [j for j in jobs if "--dry-run" not in j and (j[0] in WRITES or (j[0] in SAVES and "--save" in j))]
    if any(j[0] in QUEUE and "--dry-run" not in j for j in jobs) and not cfg.get("render.save_queue_asset", False, "style"):
        raise SystemExit("后台排的队列在退出后就没了：先在 [style_overrides.render] 写 save_queue_asset = true，队列会存成 <content_root>/MRQ_<项目名>")
    if saving and len(jobs) > 1: raise SystemExit("会写工程的步骤只能单独跑（几个进程同时存一个工程会互相覆盖）")
    if not opts["print"]:
        pids = editors_with(up)
        if saving and pids is None: raise SystemExit("查不到有没有编辑器开着这个工程，不敢写入；请在编辑器里运行这个步骤")
        if saving and pids: raise SystemExit(f"工程正被编辑器打开（进程 {pids}）：关掉以后再写入")
        if pids: print(f"⚠ 工程正被编辑器打开（进程 {pids}）：读到的是磁盘上最后保存的内容")
    base = tempfile.mkdtemp(prefix="mmdkit_ue_"); queue = [(k, j) for k, j in enumerate(jobs)]; live, ok = [], True; cap = max(1, int(h.get("max_parallel", 3)))
    try:
        while queue or live:
            while queue and len(live) < cap:
                k, j = queue.pop(0); work = os.path.join(base, str(k)); os.makedirs(work); cmd = command(cfg, up, j, work)
                if opts["print"]: print(subprocess.list2cmdline(cmd)); print("  MMDKIT_ARGS=" + "|".join([project] + j)); continue
                live.append((start(cmd, project, j, work, h.get("affinity", 0)), j, work, time.time()))
            for x in list(live):
                p, j, work, t0 = x; late = time.time() - t0 > opts["timeout"] * 60
                if p.poll() is None and not late: continue
                if p.poll() is None:
                    print(f"⚠ {j[0]} 超过 {opts['timeout']:g} 分钟，停掉自己启动的进程 {p.pid}"); p.kill(); p.wait()
                live.remove(x); ok = show(j, work, p.returncode, time.time() - t0) and ok
            time.sleep(.3)
    except KeyboardInterrupt:
        print("已中断，停掉自己启动的进程"); return 130
    finally:
        for p, *_ in live:                                                                # 正常结束时 live 是空的
            if p.poll() is None: p.kill()
    return 0 if ok else 1


if __name__ == "__main__":
    if os.name == "nt": sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
