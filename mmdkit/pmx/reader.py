# mmdkit/pmx/reader.py — PMX 2.0 / 2.1 读取（纯 Python，UE 内外都能用）
#
# 依据：PMX 2.0/2.1 规格（felixjones 整理版 gist，见 docs/research.md §1）
#   头部 → 模型信息 → 顶点 → 面 → 贴图表 → 材质 → 骨骼 → 表情（只读名字）
# 设计：
#   - 材质的所有字段原样保留（Diffuse/Specular/Ambient/绘制标记/Edge/贴图/Sphere/Toon/Memo），用不用由 Style Profile 决定
#   - 顶点只保留位置（诊断重合面要用），其余字段按规格跳过
#   - 不依赖第三方库
import os
import struct

DEFORM_SIZES = {0: lambda s: s, 1: lambda s: 2 * s + 4, 2: lambda s: 4 * s + 16, 3: lambda s: 2 * s + 40, 4: lambda s: 4 * s + 16}
SPHERE_MODES = {0: "off", 1: "multiply", 2: "add", 3: "subtexture"}
FLAG_BITS = {"no_cull": 0x01, "ground_shadow": 0x02, "cast_shadow": 0x04, "receive_shadow": 0x08,
             "edge": 0x10, "vertex_color": 0x20, "point_draw": 0x40, "line_draw": 0x80}


class PmxError(ValueError):
    pass


class _R:
    def __init__(self, data):
        self.d, self.p = data, 0

    def take(self, fmt):
        v = struct.unpack_from("<" + fmt, self.d, self.p)
        self.p += struct.calcsize("<" + fmt)
        return v

    def one(self, fmt):
        return self.take(fmt)[0]

    def skip(self, n):
        self.p += n
        if self.p > len(self.d):
            raise PmxError(f"文件提前结束（偏移 {self.p} > {len(self.d)}）")

    def idx(self, size, signed=True):
        if size == 1:
            return self.one("b" if signed else "B")
        if size == 2:
            return self.one("h" if signed else "H")
        if size == 4:
            return self.one("i")
        raise PmxError(f"非法索引大小 {size}")


def read_pmx(path, with_geometry=False, with_morph_names=True):
    """读 PMX，返回 dict：
    header{version, encoding, additional_uv, index_sizes}, info{name, name_en, comment, comment_en},
    textures[str], materials[dict], bones[dict(name, name_en, parent, flags)], morph_names[str],
    counts{vertices, faces, materials, bones}, geometry{positions, faces}（with_geometry=True 时）"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"PMX ":
        raise PmxError("不是 PMX 文件（PMD 需先用 PMXEditor 另存为 PMX）")
    r = _R(data)
    r.skip(4)
    version = r.one("f")
    gcount = r.one("B")
    g = r.take(f"{gcount}B")
    if gcount < 8:
        raise PmxError(f"头部全局字段只有 {gcount} 个")
    enc = "utf-16-le" if g[0] == 0 else "utf-8"
    add_uv, vsz, tsz, msz, bsz, mosz, rsz = g[1:8]

    def text():
        n = r.one("i")
        b = data[r.p:r.p + n]
        r.skip(n)
        return b.decode(enc, errors="replace")

    info = dict(name=text(), name_en=text(), comment=text(), comment_en=text())

    # ---- 顶点 ----
    nv = r.one("i")
    positions = [] if with_geometry else None
    for _ in range(nv):
        if with_geometry:
            positions.append(struct.unpack_from("<3f", data, r.p))
        r.skip(32 + 16 * add_uv)
        wt = r.one("B")
        if wt not in DEFORM_SIZES:
            raise PmxError(f"未知权重类型 {wt}（偏移 {r.p}）")
        r.skip(DEFORM_SIZES[wt](bsz) + 4)   # 权重数据 + Edge 倍率
    # ---- 面 ----
    nf = r.one("i")
    faces = None
    if with_geometry:
        fmt = {1: "B", 2: "H", 4: "I"}[vsz]
        faces = list(struct.unpack_from(f"<{nf}{fmt}", data, r.p))
    r.skip(nf * vsz)
    # ---- 贴图 ----
    textures = [text() for _ in range(r.one("i"))]
    # ---- 材质 ----
    materials = []
    face_cursor = 0
    for i in range(r.one("i")):
        name, name_en = text(), text()
        diffuse = r.take("4f")
        specular = r.take("3f")
        spec_power = r.one("f")
        ambient = r.take("3f")
        flags = r.one("B")
        edge_color = r.take("4f")
        edge_size = r.one("f")
        tex_i = r.idx(tsz)
        sph_i = r.idx(tsz)
        sph_mode = r.one("B")
        toon_shared = r.one("B")
        toon_i = r.one("B") if toon_shared == 1 else r.idx(tsz)
        memo = text()
        nidx = r.one("i")

        def tex_name(k):
            return textures[k] if 0 <= k < len(textures) else None
        materials.append(dict(
            index=i, name=name, name_en=name_en,
            diffuse=list(diffuse), specular=list(specular), specular_power=spec_power, ambient=list(ambient),
            flags=flags, flag_names=[k for k, b in FLAG_BITS.items() if flags & b],
            no_cull=bool(flags & 0x01), cast_shadow=bool(flags & 0x04), receive_shadow=bool(flags & 0x08),
            ground_shadow=bool(flags & 0x02), edge=bool(flags & 0x10),
            edge_color=list(edge_color), edge_size=edge_size,
            texture_index=tex_i, texture=tex_name(tex_i),
            sphere_index=sph_i, sphere=tex_name(sph_i), sphere_mode=SPHERE_MODES.get(sph_mode, f"unknown_{sph_mode}"),
            toon_shared=toon_shared == 1, toon_index=toon_i,
            # 共享 Toon：0~9 → toon01~toon10.bmp（three.js MMDLoader 同样按 index+1 命名；见 research.md）
            toon=(f"toon{toon_i + 1:02d}.bmp" if toon_shared == 1 and 0 <= toon_i <= 9 else
                  (tex_name(toon_i) if toon_shared != 1 else None)),
            memo=memo, index_count=nidx, face_start=face_cursor // 3, face_count=nidx // 3))
        face_cursor += nidx
    if face_cursor != nf:
        raise PmxError(f"材质面数之和 {face_cursor} ≠ 总索引数 {nf}")
    # ---- 骨骼 ----
    bones = []
    for _ in range(r.one("i")):
        bn, bn_en = text(), text()
        pos = r.take("3f")
        parent = r.idx(bsz)
        r.skip(4)                              # 变形层级
        fl = r.one("H")
        if fl & 0x0001: r.skip(bsz)            # 尾端 = 骨骼索引
        else: r.skip(12)                       # 尾端 = 偏移向量
        if fl & (0x0100 | 0x0200): r.skip(bsz + 4)   # 付与
        if fl & 0x0400: r.skip(12)             # 固定轴
        if fl & 0x0800: r.skip(24)             # 本地轴
        if fl & 0x2000: r.skip(4)              # 外部亲（按实际文件为 int32）
        if fl & 0x0020:                        # IK
            r.skip(bsz + 8)
            for _ in range(r.one("i")):
                r.skip(bsz)
                if r.one("B"): r.skip(24)
        bones.append(dict(name=bn, name_en=bn_en, position=list(pos), parent=parent, flags=fl))
    # ---- 表情（只要名字；失败不影响前面的数据）----
    morph_names = []
    if with_morph_names:
        try:
            for _ in range(r.one("i")):
                mn = text(); text()
                r.skip(1)
                mt = r.one("B")
                cnt = r.one("i")
                if mt in (0, 9): per = mosz + 4
                elif mt == 1: per = vsz + 12
                elif mt == 2: per = bsz + 28
                elif mt in (3, 4, 5, 6, 7): per = vsz + 16
                elif mt == 8: per = msz + 1 + 4 * 28
                elif mt == 10: per = rsz + 1 + 24
                else: raise PmxError(f"未知表情类型 {mt}")
                r.skip(per * cnt)
                morph_names.append(mn)
        except (PmxError, struct.error) as e:
            morph_names.append(f"!!读取中断: {e}")
    out = dict(path=os.path.abspath(path), header=dict(version=round(version, 3), encoding=enc, additional_uv=add_uv,
               index_sizes=dict(vertex=vsz, texture=tsz, material=msz, bone=bsz, morph=mosz, rigid=rsz)),
               info=info, textures=textures, materials=materials, bones=bones, morph_names=morph_names,
               counts=dict(vertices=nv, faces=nf // 3, materials=len(materials), bones=len(bones)))
    if with_geometry:
        out["geometry"] = dict(positions=positions, faces=faces)
    return out


def resolve_texture_path(pmx_path, rel, search_dirs=()):
    """PMX 里的贴图路径（相对 PMX 所在文件夹，Windows 分隔符）→ 实际文件；找不到返回 None。
    大小写不敏感（Windows 上建的模型常和实际文件名大小写不一致）"""
    if not rel:
        return None
    rel = rel.replace("\\", "/")
    bases = [os.path.dirname(os.path.abspath(pmx_path))] + [d for d in search_dirs if d]
    for base in bases:
        p = os.path.join(base, rel)
        if os.path.isfile(p):
            return p
        # 逐级按小写匹配
        cur = base
        ok = True
        for part in rel.split("/"):
            if not os.path.isdir(cur):
                ok = False; break
            hit = next((e for e in os.listdir(cur) if e.lower() == part.lower()), None)
            if hit is None:
                ok = False; break
            cur = os.path.join(cur, hit)
        if ok and os.path.isfile(cur):
            return cur
    return None
