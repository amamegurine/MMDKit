# tools/check_project.py — 离线检查（不需要 UE）：配置检查 + PMX 材质清单 + 材质方案 + 镜头 VMD 里可疑的切镜
#
# 用法（普通 Python 3.11+；3.10 及以下需要 pip install tomli）：
#   python tools/check_project.py projects/<项目>/project.toml [--alpha] [--out 方案.json]
#     --alpha  读贴图统计 alpha（纯 Python 解码 PNG，大贴图较慢），作为 blend = "pmx_auto" 的依据
#     --out    把材质方案（每个材质的模型/参数/贴图/来源 trace）写成 JSON，方便审阅和对比
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mmdkit.config.loader import load_project          # noqa: E402
from mmdkit.config.validate import validate             # noqa: E402
from mmdkit.pmx.inventory import build_inventory        # noqa: E402
from mmdkit.style.resolve import resolve_all            # noqa: E402
from mmdkit.report import Report                        # noqa: E402
from mmdkit.vmd import read_camera, report_suspect_cuts # noqa: E402


def main(argv):
    if not argv:
        print(__doc__ or "用法：python tools/check_project.py <project.toml> [--alpha] [--out plan.json]"); return 2
    path = argv[0]
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    cfg = load_project(path)
    r = Report("离线检查")
    r.info(f"项目 {cfg.get('project.name')}，风格 {cfg.style['meta'].get('profiles')}，读取文件 {len(cfg.sources)} 个")
    validate(cfg, r)
    inv, _ = build_inventory(cfg.require("paths.pmx"), cfg.get("paths.texture_search", []) or [], geometry=True,
                             alpha="--alpha" in argv, report=r)
    plan, _ = resolve_all(inv, cfg, r)
    for m in plan["masters"].values():
        r.info(f"母材质 {m['name']}（{m['master']}{'，半透明' if m['translucent'] else ''}）← 模型 {m['models']}，材质 {m['members']}")
    for s in plan["materials"]:
        r.info(f"#{s['index']:02d} {s['name'][:26]:26s} {s['model']:13s} {s['blend']:11s}{' 双面' if s['two_sided'] else ''}"
               f"{' +描边' if s['outline'].get('enabled') else ''}")
    vmd = cfg.get("paths.camera_vmd")
    if vmd:
        try:
            keys, _ = read_camera(vmd, r)
            report_suspect_cuts(keys, r, cfg.get("camera.cuts_removed", []) or [])
        except (OSError, ValueError) as e:
            r.warn(f"读不到镜头 VMD，没有检查切镜：{e}")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(dict(inventory=inv, plan=plan), fh, ensure_ascii=False, indent=1, default=str)
        r.info(f"方案已写入 {out}")
    r.summary()
    return 1 if r.errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
