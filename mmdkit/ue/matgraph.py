# mmdkit/ue/matgraph.py — 材质节点图构建辅助（不含任何风格数值）
import re

import unreal

from ..compile_result import check_recompile
from .base import MEL, EAL

SAMPLER = {"color": unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, "sphere": unreal.MaterialSamplerType.SAMPLERTYPE_COLOR,
           "normal": unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, "mask": unreal.MaterialSamplerType.SAMPLERTYPE_MASKS}


class Graph:
    """建节点：自动排版；连线失败、针脚不存在都记到 report（作为错误，因为材质一定不对）"""
    def __init__(self, mat, report, default_tex):
        self.m, self.r, self.y, self.tex_default = mat, report, {}, default_tex

    def n(self, cls, col, **props):
        y = self.y.get(col, 0); self.y[col] = y + 140
        e = MEL.create_material_expression(self.m, cls, -1800 + col * 300, y)
        for k, v in props.items():
            e.set_editor_property(k, v)
        return e

    def c(self, a, ao, b, bi):
        if not MEL.connect_material_expressions(a, ao, b, bi):
            self.r.error(f"{self.m.get_name()}: 连线失败 {a.get_class().get_name()}.{ao or '0'} → {b.get_class().get_name()}.{bi or '0'}")

    def p(self, a, ao, prop):
        if not MEL.connect_material_property(a, ao, prop):
            self.r.error(f"{self.m.get_name()}: 接到 {prop} 失败")

    def scalar(self, name, v, group="MMD"):
        return self.n(unreal.MaterialExpressionScalarParameter, 0, parameter_name=name, default_value=float(v), group=group)

    def vector(self, name, v, group="MMD"):
        return self.n(unreal.MaterialExpressionVectorParameter, 0, parameter_name=name, default_value=unreal.LinearColor(*v), group=group)

    def tex(self, name, kind, uv=None):
        e = self.n(unreal.MaterialExpressionTextureSampleParameter2D, 1, parameter_name=name, group="Textures",
                   texture=self.tex_default[kind], sampler_type=SAMPLER[kind])
        if uv is not None:
            self.c(uv, "", e, "UVs")
        return e

    def op(self, cls, a, ao, b, bo, col):
        e = self.n(cls, col); self.c(a, ao, e, "A"); self.c(b, bo, e, "B"); return e

    def const(self, v, col=1):
        return self.n(unreal.MaterialExpressionConstant, col, r=float(v))

    def lerp(self, a, ao, b, bo, t, to, col):
        e = self.n(unreal.MaterialExpressionLinearInterpolate, col)
        self.c(a, ao, e, "A"); self.c(b, bo, e, "B"); self.c(t, to, e, "Alpha"); return e

    def pins(self, node, label):
        """返回 pin(key, src, out="")：按规范化名字连到节点输入；没有这个针脚 → 错误"""
        names = {re.sub(r"[^a-z0-9]", "", s.lower()): s for s in MEL.get_material_expression_input_names(node)}

        def pin(key, a, ao=""):
            if key in names:
                self.c(a, ao, node, names[key])
            else:
                self.r.error(f"{self.m.get_name()}: {label} 没有 {key} 针脚（有 {list(names.values())}）")
        return pin, names


def compile_and_check(m, report):
    """重新编译并保存。返回 True 仅当 UE 5.8 的 recompile_material 明确返回空错误列表；
    非空 → 编译错误；None / 异常 / 无法判断 → 警告。以上非 True 的情况调用方都不得写构图签名。"""
    ok = check_recompile(lambda: MEL.recompile_material(m), m.get_name(), report)
    EAL.save_loaded_asset(m, False)
    return ok
