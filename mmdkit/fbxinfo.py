# mmdkit/fbxinfo.py — 读二进制 FBX 的概要（纯 Python，无第三方依赖，离线可跑）
#
# 只读文件结构，不做任何转换；用来在导入 UE 之前回答：这个 FBX 是谁导出的、坐标轴和单位、帧率、
# 动画多长、有几根骨骼、有没有蒙皮、有没有 Morph（Shape Key）、材质槽叫什么。
# 不支持 ASCII FBX（直接报错，不猜）。大文件也只扫描节点头，数组数据直接跳过。
#
# 依据：Autodesk FBX 二进制格式（节点：EndOffset / NumProperties / PropertyListLen / NameLen；
#   7.5 起前三个字段是 64 位）。已用 Blender 内置 FBX 导出的文件核对过结构；其他导出软件未核对。
import os
import struct

KTIME_PER_SEC = 46186158000            # FBX 的时间单位（KTime）
MAGIC = b"Kaydara FBX Binary  \x00"
# FBX TimeMode → 帧率（只列出明确的；14 = 自定义，读 CustomFrameRate）
TIME_MODE_FPS = {1: 120.0, 2: 100.0, 3: 60.0, 4: 50.0, 5: 48.0, 6: 30.0, 10: 25.0, 11: 24.0, 15: 96.0, 16: 72.0}
AXIS_NAME = {0: "X", 1: "Y", 2: "Z"}
MAX_DEPTH = 32


class FbxError(ValueError):
    pass


class _Reader:
    def __init__(self, f, size, big):
        self.f, self.size, self.big = f, size, big

    def unpack(self, fmt):
        n = struct.calcsize(fmt)
        b = self.f.read(n)
        if len(b) < n:
            raise FbxError("文件被截断（读到文件末尾）")
        return struct.unpack(fmt, b)

    def prop(self):
        t = self.f.read(1)
        if not t:
            raise FbxError("文件被截断（属性）")
        t = t.decode("latin-1")
        scalar = {"Y": "<h", "C": "<B", "I": "<i", "F": "<f", "D": "<d", "L": "<q"}
        if t in scalar:
            return self.unpack(scalar[t])[0]
        if t in "fdlib":                                   # 数组：跳过数据，只保留长度
            n, _enc, clen = self.unpack("<III")
            self.f.seek(clen, 1)
            return ("array", t, n)
        if t in "SR":
            n, = self.unpack("<I")
            b = self.f.read(n)
            if len(b) < n:
                raise FbxError("文件被截断（字符串）")
            return b.decode("utf-8", "replace") if t == "S" else ("raw", n)
        raise FbxError(f"未知的属性类型 {t!r}（文件损坏或不是 FBX 7.x 二进制）")

    def node(self, path, descend):
        """读一个节点。descend(path_tuple) 决定是否读子节点。返回 (name, props, children) 或 None（空记录）"""
        if len(path) > MAX_DEPTH:
            raise FbxError("节点嵌套过深（文件损坏？）")
        start = self.f.tell()
        end, nprops, plen, nlen = self.unpack("<QQQB" if self.big else "<IIIB")
        if end == 0:
            return None
        if end > self.size or end <= start:
            raise FbxError(f"节点结束位置无效（{end}，文件大小 {self.size}）：文件损坏或被截断")
        name = self.f.read(nlen).decode("utf-8", "replace")
        pstart = self.f.tell()
        props = []
        try:
            for _ in range(nprops):
                props.append(self.prop())
        except FbxError:
            if self.f.tell() > pstart + plen or end > self.size:
                raise
        self.f.seek(pstart + plen)
        kids = []
        p = path + (name,)
        if self.f.tell() < end and descend(p):
            while self.f.tell() < end:
                k = self.node(p, descend)
                if k is None:
                    break
                kids.append(k)
        self.f.seek(end)
        return name, props, kids


_DESCEND = {("GlobalSettings",), ("GlobalSettings", "Properties70"),
            ("Objects", "AnimationStack"), ("Objects", "AnimationStack", "Properties70")}


def _descend(path):
    return len(path) == 1 and path[0] in ("GlobalSettings", "Objects") or path in _DESCEND


def _name(p):
    """FBX 对象名：'名字\\x00\\x01类别' → '名字'"""
    return str(p).split("\x00")[0] if isinstance(p, str) else str(p)


def _p70(node):
    """Properties70 → {名字: 值（第一个值）}"""
    out = {}
    for k in node[2]:
        if k[0] == "P" and k[1]:
            out[str(k[1][0])] = k[1][4] if len(k[1]) > 4 else None
    return out


def read_fbx(path):
    """返回概要 dict。失败抛 FbxError。"""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(27)
        if head[:4] == b"; FB" or head[:2] == b"; ":
            raise FbxError("这是 ASCII FBX：不支持。请用二进制 FBX 导出（Blender 的 FBX 导出默认就是二进制）")
        if len(head) < 27 or head[:21] != MAGIC:
            raise FbxError("不是二进制 FBX（文件头不对）")
        version = struct.unpack("<I", head[23:27])[0]
        rd = _Reader(f, size, version >= 7500)
        tops = []
        while f.tell() < size:
            n = rd.node((), _descend)
            if n is None:
                break
            tops.append(n)

    info = dict(path=path, size=size, version=version, creator=None, up_axis=None, up_sign=None, front_axis=None,
                front_sign=None, unit_scale=None, time_mode=None, fps=None, custom_fps=None,
                bones=[], nulls=[], meshes=[], materials=[], geometry=dict(mesh=0, shape=0, other=0),
                deformers=dict(Skin=0, Cluster=0, BlendShape=0, BlendShapeChannel=0, other=0),
                anim_stacks=[], curve_nodes=0, curves=0, problems=[])
    for n in tops:
        if n[0] == "Creator" and n[1]:
            info["creator"] = str(n[1][0])
        elif n[0] == "GlobalSettings":
            gs = {}
            for k in n[2]:
                if k[0] == "Properties70":
                    gs = _p70(k)
            info["up_axis"], info["up_sign"] = AXIS_NAME.get(gs.get("UpAxis")), gs.get("UpAxisSign")
            info["front_axis"], info["front_sign"] = AXIS_NAME.get(gs.get("FrontAxis")), gs.get("FrontAxisSign")
            info["unit_scale"] = gs.get("UnitScaleFactor")
            info["time_mode"], info["custom_fps"] = gs.get("TimeMode"), gs.get("CustomFrameRate")
            tm = gs.get("TimeMode")
            info["fps"] = TIME_MODE_FPS.get(tm) if tm != 14 else gs.get("CustomFrameRate")
            if info["fps"] is None and gs.get("CustomFrameRate"):
                info["fps"] = float(gs["CustomFrameRate"])
        elif n[0] == "Objects":
            for k in n[2]:
                props = k[1]
                sub = props[2] if len(props) > 2 and isinstance(props[2], str) else ""
                nm = _name(props[1]) if len(props) > 1 else ""
                if k[0] == "Model":
                    {"LimbNode": info["bones"], "Mesh": info["meshes"]}.get(sub, info["nulls"]).append(nm)
                elif k[0] == "Material":
                    info["materials"].append(nm)
                elif k[0] == "Geometry":
                    info["geometry"]["mesh" if sub == "Mesh" else "shape" if sub == "Shape" else "other"] += 1
                elif k[0] == "Deformer":
                    info["deformers"][sub if sub in info["deformers"] else "other"] += 1
                elif k[0] == "AnimationStack":
                    ps = {}
                    for kk in k[2]:
                        if kk[0] == "Properties70":
                            ps = _p70(kk)
                    a, b = ps.get("LocalStart", 0) or 0, ps.get("LocalStop", 0) or 0
                    info["anim_stacks"].append(dict(name=nm, start_s=a / KTIME_PER_SEC, length_s=(b - a) / KTIME_PER_SEC))
                elif k[0] == "AnimationCurveNode":
                    info["curve_nodes"] += 1
                elif k[0] == "AnimationCurve":
                    info["curves"] += 1
    return info
