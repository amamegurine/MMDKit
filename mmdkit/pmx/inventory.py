# mmdkit/pmx/inventory.py — PMX → 材质清单（离线 / UE 内都可调用）
#   清单 = PMX 原始字段 + 贴图实际路径 + 缺失检查 + 可选的几何/alpha 诊断。
#   清单只描述「模型里有什么」，不做任何风格决定；风格由 style/resolve.py 根据 Profile 决定。
import json
import os

from .reader import read_pmx, resolve_texture_path
from .diagnostics import coincident_opposite_faces
from ..image import read_image, alpha_stats, ImageError
from ..report import Report


def build_inventory(pmx_path, search_dirs=(), geometry=True, alpha=False, report=None):
    r = report or Report("材质清单")
    pmx = read_pmx(pmx_path, with_geometry=geometry)
    diag = coincident_opposite_faces(pmx) if geometry else {}
    mats = []
    for m in pmx["materials"]:
        e = {k: m[k] for k in ("index", "name", "name_en", "diffuse", "specular", "specular_power", "ambient",
                               "flags", "flag_names", "no_cull", "cast_shadow", "receive_shadow", "ground_shadow",
                               "edge", "edge_color", "edge_size", "texture", "sphere", "sphere_mode",
                               "toon_shared", "toon_index", "toon", "memo", "face_count")}
        e["paths"] = {}
        for slot in ("texture", "sphere", "toon"):
            rel = m[slot]
            if not rel:
                continue
            if slot == "toon" and m["toon_shared"]:
                e["paths"]["toon"] = None            # MMD 内置 toon01~10，不在模型文件夹里
                e.setdefault("notes", []).append(f"共享 Toon {rel}（MMD 内置，需要时把 MMD Data 文件夹加进 search_dirs）")
                p = resolve_texture_path(pmx_path, rel, search_dirs)
                if p: e["paths"]["toon"] = p
                continue
            p = resolve_texture_path(pmx_path, rel, search_dirs)
            e["paths"][slot] = p
            if p is None:
                if rel.replace("\\", "/").endswith("/"):
                    r.warn(f"#{m['index']} {m['name']}: {slot} 路径只有文件夹 '{rel}'（模型本身的空引用）")
                else:
                    r.warn(f"#{m['index']} {m['name']}: 找不到 {slot} '{rel}'")
        if m["sphere_mode"] == "subtexture":
            r.warn(f"#{m['index']} {m['name']}: Sphere 模式 3（追加 UV 作为 Sub Texture）—— 模板目前没有实现，按关闭处理")
        if diag:
            e["geometry"] = diag[m["index"]]
            g = diag[m["index"]]
            if g["pairs"]:
                r.warn(f"#{m['index']} {m['name']}: {g['pairs']} 对重合反向面 → 不要设成双面（会 z-fighting）")
        if alpha and e["paths"].get("texture"):
            try:
                img = read_image(e["paths"]["texture"])
                tr, semi = alpha_stats(img)
                e["alpha"] = dict(transparent=round(tr, 4), semi=round(semi, 4))
            except (ImageError, OSError) as ex:
                e["alpha"] = dict(error=str(ex))
        mats.append(e)
    inv = dict(pmx=pmx["path"], info=pmx["info"], header=pmx["header"], counts=pmx["counts"],
               textures=pmx["textures"], bones=[b["name"] for b in pmx["bones"]], morphs=pmx["morph_names"],
               materials=mats)
    return inv, r


def save_inventory(inv, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(inv, fh, ensure_ascii=False, indent=1)
