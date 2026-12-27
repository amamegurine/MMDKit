# scripts/ue_run.py — UE 编辑器里运行的唯一入口
#
# 用法（UE 输出日志的 Cmd 栏）：
#   py "<MMDKit>/scripts/ue_run.py" <项目配置.toml> <步骤> [--dry-run] [--save] [--stage=pre|queue|all]
# 步骤：
#   check       只读：配置检查 + 材质方案（不碰 UE 资产）
#   materials   贴图/渐变/母材质/实例/挂到网格体
#   camera      VMD 镜头 → 序列（只重建相机、Camera Cuts、音频；没有动画轨时按 ue.animation 建）
#   lighting    布光（按 [lighting]）
#   focus       逐帧烘焙对焦（[post.focus]）
#   post        后期盒子、边缘光、遮罩、接地影
#   character   只读：已导入的骨骼网格体/动画能不能用（骨骼名、材质槽 ↔ PMX、Morph、骨架、动画长度、导入设置）
#   shots       按 [switch] 在镜头切换处换角色、换场景
#   particles   按 [[particles]] 建 Niagara 粒子并放进序列（要引擎插件 NiagaraToolsets，只在搭建时用）
#   cuts        高帧率出片前：把切镜前一帧的关键帧改成「保持」（只改插值方式）
#   physics     头发 / 布料物理：--mode=status（只看）| baked（固定动画）| live（实时物理）
#   bake        把录好的物理写成动画并切到固定动画
#   record      录物理（只能由 tools/ue_headless.py 启动）：--take= --range=起-止 --actor= --setup=<脚本.py>
#   stills      按顺序播放并出小图（同上）：--frames=1,2 | --every=150，--size= --lead= --alone --out=
#   preflight   出片前体检（只读）。--stage=pre 只查排队前的项目；queue 只查渲染队列；默认 all
#   render      排渲染队列（只排队，不启动）
#   go          preflight(pre) → render 排队 → preflight(queue)；任何一段失败都停下。从不启动渲染
# 每个修改步骤都分「计划 → 执行」：计划阶段做全部只读检查（定位、绑定、API、范围、骨骼采样验证），
#   计划有错误就不执行任何写入。--dry-run = 只跑计划阶段。read_only 项目只能 Dry Run / check / preflight。
# --save：shots / physics / bake 保存序列和关卡，particles / cuts 保存序列；preflight / go 保存本项目内容路径下的未保存资产 + 当前关卡（不会保存其他未保存的工作）。
# 每次运行都会重新加载 mmdkit（改了代码不用重启 UE）。日志最后只输出一次汇总。
import importlib
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

STEPS = ("check", "character", "materials", "camera", "lighting", "focus", "post", "shots", "particles", "cuts", "physics", "bake", "record", "stills", "preflight", "render", "go")


def _reload():
    for name in sorted([m for m in sys.modules if m == "mmdkit" or m.startswith("mmdkit.")], key=len, reverse=True):
        del sys.modules[name]
    importlib.invalidate_caches()


VALUE_OPTS = {"stage", "mode", "take", "range", "actor", "setup", "frames", "every", "size", "lead", "out"}      # 需要取值的选项：--stage=queue 与 --stage queue 两种写法都接受


def parse_args(argv):
    args, flags = [], {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            k, eq, v = a[2:].partition("=")
            if not eq and k in VALUE_OPTS and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                v = argv[i + 1]; i += 1
            flags[k] = v or True
        else:
            args.append(a)
        i += 1
    return args, flags


def main(argv):
    _reload()
    from mmdkit.config.loader import load_project, ConfigError
    from mmdkit.config.validate import validate
    from mmdkit.report import Report, FlowError
    args, flags = parse_args(argv)
    if len(args) < 2 or args[1] not in STEPS:
        print(f"用法：py \".../scripts/ue_run.py\" <项目配置.toml> <{'|'.join(STEPS)}> [--dry-run] [--save] [--stage=pre|queue|all]")
        return None
    if len(args) > 2:
        print(f"多余的参数 {args[2:]}：只接受 <项目配置.toml> <步骤>；选项写成 --stage=queue 或 --stage queue")
        return None
    for k in VALUE_OPTS:
        if flags.get(k) is True:
            print(f"--{k} 缺少取值（例如 --{k}=queue）")
            return None
    proj, step = args[0], args[1]
    dry = bool(flags.get("dry-run"))
    rep = Report(f"MMDKit:{step}", dry_run=dry)
    save, running = bool(flags.get("save")) and not dry, False       # running：逐帧播放的步骤还没结束，由它自己收尾
    try:
        cfg = load_project(proj)
        validate(cfg, rep)
        rep.raise_if_errors("配置检查")
        if step == "check":
            from mmdkit.ue.materials import make_plan, summarize
            inv, plan = make_plan(cfg, rep); summarize(plan, rep)
        elif step == "character":
            from mmdkit.ue import character; character.run(cfg, rep, dry)
        elif step == "materials":
            from mmdkit.ue import materials; materials.run(cfg, rep, dry)
        elif step == "camera":
            from mmdkit.ue import camera; camera.run(cfg, rep, dry)
        elif step == "lighting":
            from mmdkit.ue import lighting; lighting.run(cfg, rep, dry)
        elif step == "focus":
            from mmdkit.ue import focus; focus.run(cfg, rep, dry)
        elif step == "post":
            from mmdkit.ue import post; post.run(cfg, rep, dry)
        elif step == "shots":
            from mmdkit.ue import switching; switching.run(cfg, rep, dry, save)
        elif step == "particles":
            from mmdkit.ue import particles; particles.run(cfg, rep, dry, save)
        elif step == "cuts":
            from mmdkit.ue import cutkeys; cutkeys.run(cfg, rep, dry, save)
        elif step == "physics":
            from mmdkit.ue import physics; physics.run(cfg, rep, flags.get("mode") or "status", save)
        elif step == "bake":
            from mmdkit.ue import physics; physics.bake(cfg, rep, save)
        elif step in ("record", "stills"):
            from mmdkit.ue import play; running = getattr(play, step)(cfg, rep, flags, lambda: finish(rep))
        elif step == "preflight":
            from mmdkit.ue import preflight
            preflight.run(cfg, rep, stage=flags.get("stage", "all"), save=bool(flags.get("save")) and not dry)
        elif step == "render":
            from mmdkit.ue import render; render.run(cfg, rep, dry)
        elif step == "go":
            from mmdkit.ue import preflight, render
            rep.info("── 1/3 排队前体检 ──")
            preflight.run(cfg, rep, stage="pre")           # 有严重问题会抛 FlowError，不会排队
            rep.info("── 2/3 排渲染队列（不启动渲染）──")
            render.run(cfg, rep, dry)
            if dry:
                rep.info("── 3/3 队列体检：DRY RUN 没有改队列，跳过 ──")
            else:
                rep.info("── 3/3 队列体检 ──")
                preflight.run(cfg, rep, stage="queue", save=bool(flags.get("save")))
    except FlowError as e:
        if not rep.errors:
            rep.error(str(e))
        else:
            rep.info(f"⛔ 已中止：{e}")
    except ConfigError as e:
        rep.error(f"配置错误：{e}")
    except Exception as e:                                  # 未预期的异常：记录完整堆栈，保证汇总仍然只输出一次且在最后
        rep.error(f"未预期的异常 {type(e).__name__}: {e}")
        for line in traceback.format_exc().rstrip().splitlines():
            rep._emit("error", "  " + line)
    finally:
        if not running: finish(rep)
    return rep


def finish(rep):
    """唯一的收尾：输出汇总；后台启动时把结果交给启动器并退出编辑器"""
    rep.summary()
    out = os.environ.get("MMDKIT_RESULT")
    if out:
        rep.to_json(out + ".part"); os.replace(out + ".part", out)      # 写完整了才让启动器看到
        import unreal
        unreal.SystemLibrary.quit_editor()


def _argv():
    g = globals().get("MMDKIT_ARGS")                 # 也可以 runpy.run_path(..., init_globals={"MMDKIT_ARGS": [...]})
    if g:
        return list(g)
    if len(sys.argv) > 1:
        return sys.argv[1:]
    env = os.environ.get("MMDKIT_ARGS")
    return env.split("|") if env else []


if __name__ == "__main__" or globals().get("MMDKIT_ARGS") or "unreal" in sys.modules:
    main(_argv())
