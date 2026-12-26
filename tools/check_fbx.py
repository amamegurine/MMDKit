# tools/check_fbx.py — 离线检查 FBX 能不能交给 MMDKit 用（不需要 UE，不需要 Blender）
#
# 用法（普通 Python 3.8+；读项目配置需要 3.11+ 或 pip install tomli）：
#   python tools/check_fbx.py <file.fbx>                       只看 FBX 本身（导出者、轴、帧率、骨骼、动画、Morph、材质）
#   python tools/check_fbx.py <file.fbx> <project.toml>        再按项目配置核对：帧率、序列长度、[bones]、PMX 材质名、[character_import]
#   选项：--json out.json   把概要写成 JSON
# 有错误（骨骼对不上、没有蒙皮、材质名对不上 PMX、没有动画曲线…）退出码 1。
# FBX 路径也可以写在项目配置 [character_import] fbx 里，这时命令行可以只给配置。
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mmdkit import charcheck                     # noqa: E402
from mmdkit.fbxinfo import read_fbx, FbxError    # noqa: E402
from mmdkit.report import Report                 # noqa: E402


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    out = argv[argv.index("--json") + 1] if "--json" in argv else None
    if out in args:
        args.remove(out)
    if not args:
        print(__doc__); return 2
    fbx = proj = None
    for a in args:
        if a.lower().endswith(".fbx"): fbx = a
        elif a.lower().endswith((".toml", ".json")): proj = a
        else:
            print(f"不认识的参数 {a}"); return 2
    rep = Report("MMDKit:check_fbx")
    kw = {}
    if proj:
        from mmdkit.config.loader import load_project, ConfigError
        try:
            cfg = load_project(proj)
        except ConfigError as e:
            rep.error(f"配置错误：{e}"); rep.summary(); return 1
        opts, errs = charcheck.options(cfg.get("character_import"))
        for e in errs: rep.error(e)
        fbx = fbx or opts.get("fbx") or None
        fr = cfg.get("timing.frame_range")
        pmx_names = None
        pmx = cfg.get("paths.pmx")
        if pmx and os.path.exists(pmx):
            from mmdkit.pmx.reader import read_pmx
            try:
                pmx_names = [m["name"] for m in read_pmx(pmx, with_geometry=False)["materials"]]
            except Exception as e:                    # noqa: BLE001
                rep.warn(f"读不了 PMX {pmx}：{e}（跳过材质名对照）")
        elif pmx:
            rep.warn(f"PMX 不存在：{pmx}（跳过材质名对照）")
        kw = dict(fps=cfg.get("timing.fps"), seq_frames=(fr[1] - fr[0]) if fr and fr[1] > fr[0] else None,
                  bones_cfg=cfg.get("bones"), opts=opts, pmx_names=pmx_names,
                  hold_last_frame=cfg.get("camera.hold_last_frame", True), slot_order_fallback=bool(cfg.get("ue.slot_order_fallback")),
                  expect_animation=bool(cfg.get("ue.animation")))
    if not fbx:
        rep.error("没有指定 FBX：命令行给 .fbx 路径，或在项目配置 [character_import] fbx 里写")
        rep.summary(); return 1
    try:
        info = read_fbx(fbx)
    except (FbxError, OSError) as e:
        rep.error(f"读不了 FBX {fbx}：{e}"); rep.summary(); return 1
    if not errs_only(rep):
        charcheck.check_fbx(info, rep, **kw)
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=1)
        rep.info(f"概要已写入 {out}")
    rep.summary()
    return 1 if rep.errors else 0


def errs_only(rep):
    return bool(rep.errors)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
