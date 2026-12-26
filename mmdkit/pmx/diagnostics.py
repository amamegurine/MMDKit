# mmdkit/pmx/diagnostics.py — 模型几何诊断（离线）
#   重合反向面：位置完全相同、绕向相反的两个三角形（模型自己做了正反两面）。
#     这类材质如果在 UE 里设成双面，两层会在同一深度上互相打架（z-fighting）→ 方块状暗斑。
#     实例：某个模型的裙摆材质实测有 294 对，就是这个问题。
#   退化三角形：三个顶点里有两个位置重合（面积 0）
from collections import defaultdict


def _key(p, eps):
    return (round(p[0] / eps), round(p[1] / eps), round(p[2] / eps))


def coincident_opposite_faces(pmx, eps=1e-4):
    """返回 {材质序号: dict(pairs=重合反向面对数, same=重合同向面对数, degenerate=退化面数, cross=与其他材质重合的面数)}
    pmx 需要 read_pmx(..., with_geometry=True)"""
    geo = pmx.get("geometry")
    if not geo:
        raise ValueError("需要 read_pmx(path, with_geometry=True)")
    pos, faces = geo["positions"], geo["faces"]
    owner = {}
    for m in pmx["materials"]:
        for f in range(m["face_start"], m["face_start"] + m["face_count"]):
            owner[f] = m["index"]
    by_set = defaultdict(list)            # 无序位置集合 → [(面序号, 有序键)]
    out = {m["index"]: dict(pairs=0, same=0, degenerate=0, cross=0) for m in pmx["materials"]}
    for f in range(len(faces) // 3):
        ks = [_key(pos[faces[3 * f + i]], eps) for i in range(3)]
        if len(set(ks)) < 3:
            out[owner[f]]["degenerate"] += 1
            continue
        # 规范化绕向：从最小顶点开始旋转
        j = ks.index(min(ks)); ordered = tuple(ks[j:] + ks[:j])
        by_set[frozenset(ks)].append((f, ordered))
    for lst in by_set.values():
        if len(lst) < 2:
            continue
        for a in range(len(lst)):
            for b in range(a + 1, len(lst)):
                fa, oa = lst[a]; fb, ob = lst[b]
                ma, mb = owner[fa], owner[fb]
                if ma != mb:
                    out[ma]["cross"] += 1; out[mb]["cross"] += 1
                    continue
                if oa == ob: out[ma]["same"] += 1
                else: out[ma]["pairs"] += 1
    return out
