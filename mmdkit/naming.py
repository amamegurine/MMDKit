# mmdkit/naming.py — 材质槽名的归一化与「槽 ↔ PMX 材质」对应（纯 Python，离线可测）
#   UE 导入 FBX 后，材质槽名可能和 PMX 原名不完全一样（Blender 给同名材质加 .001、空格或符号被替换等）。
#   materials 步骤按「归一化后的名字」把槽对应到 PMX 材质；重名时按顺序对应。
#   这里是唯一的实现：UE 里的 materials 步骤和离线的 FBX 检查（tools/check_fbx.py）用同一份，检查结果才可信。
import re


def norm_slot(s):
    """去掉末尾的 .001 / _001 序号，转小写，只保留字母数字和日文/汉字"""
    s = re.sub(r"[._]\d{3}$", "", s.strip().lower())
    return re.sub(r"[^0-9a-z぀-ヿ一-鿿]", "", s)


def map_slots(slot_names, items):
    """slot_names: 网格体（或 FBX）里的材质槽名列表；items: [(PMX 材质名, 材质序号)]。
    返回 {槽序号: 材质序号}，没对上的槽不在结果里。重名按顺序对应。"""
    by_name = {}
    for name, idx in items:
        by_name.setdefault(norm_slot(name), []).append(idx)
    mapping = {}
    for i in sorted(range(len(slot_names)), key=lambda i: (norm_slot(slot_names[i]), slot_names[i])):
        lst = by_name.get(norm_slot(slot_names[i]))
        if lst:
            mapping[i] = lst.pop(0)
    return mapping
