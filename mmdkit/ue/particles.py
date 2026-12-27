# mmdkit/ue/particles.py — particles 步骤：按 [[particles]] 建 Niagara 系统，放进序列（关卡不改）
#   UE 5.8 实测：Niagara 的脚本接口在实验插件 NiagaraToolsets 里，要用 JSON 调；只在搭建时需要，渲染时不需要。
#   粒子放成序列里的「可生成对象」，每段帧自己生成、自己消失；挂在角色上，取样的是动画和物理都算完之后的骨骼。
import hashlib, json, unreal

from .. import particles as P
from ..ledger import Ledger
from .base import EAL, bindings_for_actor, ensure_writable, find_actor, graph_unchanged, load_or_create, mark_graph, save
from .lifecycle import close_open_sequence, refresh_sequencer, remove_binding

TOOL = "NiagaraToolsets.NiagaraToolset_System"; TAG = "MMDKit_Particles"; MEL = unreal.MaterialEditingLibrary; MAT = "M_MMDKit_Spark"
BASE = "/Niagara/DefaultAssets/DefaultSystem.DefaultSystem"; MODS = "/Niagara/Modules/"
SPAWN, UPDATE, EMIT = "ParticleSpawnScript", "ParticleUpdateScript", "EmitterUpdateScript"
SPARK = """float2 p=(UV-0.5)*2.0; float r=length(p); float c=exp(-r*r*26.0)+0.22*exp(-r*r*5.0);
float s=exp(-abs(p.x)*26.0)*exp(-abs(p.y)*3.6)+exp(-abs(p.y)*26.0)*exp(-abs(p.x)*3.6);
return lerp(c,c*0.8+s*0.9,Star)*saturate((1.0-r)*4.0)*lerp(1.0,4.0*Age*(1.0-Age),Blink);"""


class ToolError(Exception): pass


def ready(): return hasattr(unreal, "ToolsetRegistry") and hasattr(unreal, "NiagaraToolset_System")
def ref(p): return {"refPath": p}


def call(tool, _set=TOOL, **a):
    r = unreal.ToolsetRegistry.execute_tool(_set, tool, json.dumps(a)); e = str(r.error)
    if e: raise ToolError(f"{tool}：{e[:600]}")
    try: return json.loads(r.value).get("returnValue")
    except ValueError: return None


class Emitter:
    """一个发射器里的模块和参数；写完都读回来核对"""
    def __init__(self, system, name): self.s, self.n, self.enums = ref(system), name, {}
    def at(self, script, module=None, **k): return dict(system=self.s, emitterName=self.n, scriptName=script, **({"moduleName": module} if module else {}), **k)
    def add(self, script, path): return call("AddModule", ModuleLocationRef=self.at(script), ModuleAsset=ref(f"{path}.{path.rsplit('/', 1)[1]}"))["moduleName"]
    def remove(self, script, module): call("RemoveModule", ModuleToRemove=self.at(script, module))
    def raw(self, script, module, name, struct, value):
        r = self.at(script, module, inputNameStack=[name]); call("SetStackInputData", StackInputRef=r, InputData=dict(struct=ref(struct), value=value))
        b = call("GetStackInputData", StackInputRef=r)
        if not b or b["struct"]["refPath"] != struct: raise ToolError(f"{module}.{name} 写入后读回的类型不对：{str(b)[:200]}")
        return b["value"]
    def num(self, s, m, n, v): self.raw(s, m, n, "/Script/Niagara.NiagaraFloat", dict(value=float(v)))
    def vec(self, s, m, n, v): self.raw(s, m, n, "/Script/CoreUObject.Vector3f", dict(zip("xyz", map(float, v))))
    def hlsl(self, s, m, n, v): self.raw(s, m, n, "/Script/NiagaraEditor.NiagaraExt_StackInputData_HlslExpression", dict(hlslExpression=v))
    def enum(self, s, m, n, shown):
        cur = call("GetStackInputData", StackInputRef=self.at(s, m, inputNameStack=[n]))["value"]; path = cur["enum"]["refPath"]
        if path not in self.enums: self.enums[path] = entries(path)
        if shown not in self.enums[path]: raise ToolError(f"{m}.{n} 没有选项 {shown!r}（有 {list(self.enums[path])}）")
        v = self.raw(s, m, n, "/Script/NiagaraEditor.NiagaraExt_StackInputData_Enum", dict(enum=ref(path), enumName=self.enums[path][shown], displayName=shown))
        if v.get("enumName") != self.enums[path][shown]: raise ToolError(f"{m}.{n} 没有改成 {shown!r}")
    def data(self, s, m, n, **props):
        r = self.at(s, m, inputNameStack=[n]); call("SetStackInputData", StackInputRef=r, InputData=dict(struct=ref("/Script/NiagaraEditor.NiagaraExt_StackInputData_DataInterface"), value=dict(propertyValues=json.dumps(props))))
        return json.loads(call("GetStackInputData", StackInputRef=r)["value"]["propertyValues"])


def entries(path):
    """枚举的 {显示名: 内部名}"""
    d = json.loads(call("UEnum_Info", "NiagaraToolsets.NiagaraToolset_Info", Enum=ref(path)))
    return {v["DisplayName"]: f"{d['Name']}::{v['Name']}" for v in d["Values"]}


def spark_material(folder, q, report):
    """自发光叠加的小光点；Star = 1 时带十字星芒，Blink = 1 时按寿命亮起再熄灭（取样静态网格时 Niagara 里改颜色不起作用，UE 5.8 实测）"""
    star, blink = float(q["star"]), 1.0 if q["kind"] == "glint" else 0.0
    path = f"{folder}/{MAT}"; sig = hashlib.sha1(SPARK.encode()).hexdigest()[:12] + "-rgb"
    if not graph_unchanged(path, sig):
        if EAL.does_asset_exist(path): MEL.delete_all_material_expressions(unreal.load_asset(path))
        m = load_or_create(path, unreal.Material, unreal.MaterialFactoryNew(), report)
        for k, v in (("blend_mode", unreal.BlendMode.BLEND_ADDITIVE), ("shading_model", unreal.MaterialShadingModel.MSM_UNLIT), ("two_sided", True), ("used_with_niagara_sprites", True)): m.set_editor_property(k, v)
        X = lambda c, y: MEL.create_material_expression(m, c, -500, y); g = X(unreal.MaterialExpressionCustom, 0); ins = []
        for n in ("UV", "Star", "Blink", "Age"): q = unreal.CustomInput(); q.set_editor_property("input_name", n); ins.append(q)
        g.set_editor_property("inputs", ins); g.set_editor_property("code", SPARK); g.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT1)
        st, bl = X(unreal.MaterialExpressionScalarParameter, 200), X(unreal.MaterialExpressionScalarParameter, 280); st.set_editor_property("parameter_name", "Star"); bl.set_editor_property("parameter_name", "Blink")
        pc = X(unreal.MaterialExpressionParticleColor, 350); b = X(unreal.MaterialExpressionMultiply, 200)      # 不用粒子的透明度：取样静态网格时它读出来总是 0（UE 5.8 实测）
        L = MEL.connect_material_expressions; ok = [L(X(unreal.MaterialExpressionTextureCoordinate, -150), "", g, "UV"), L(st, "", g, "Star"), L(bl, "", g, "Blink"), L(X(unreal.MaterialExpressionParticleRelativeTime, 420), "", g, "Age"), L(g, "", b, "A"), L(pc, "", b, "B"), MEL.connect_material_property(b, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)]
        if not all(ok): report.error(f"粒子材质有连线失败：{ok}")
        MEL.recompile_material(m); mark_graph(m, sig, report); save(m)
    ip = f"{folder}/MI_MMDKit_Spark_{int(round(star * 100)):03d}{'B' if blink else ''}"; mi = load_or_create(ip, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew(), report)
    MEL.set_material_instance_parent(mi, unreal.load_asset(path)); MEL.set_material_instance_scalar_parameter_value(mi, "Star", star); MEL.set_material_instance_scalar_parameter_value(mi, "Blink", blink); MEL.update_material_instance(mi); save(mi); return ip


def readable_mesh(folder, q, report):
    """CPU 粒子只能取样允许 CPU 读取的网格（不允许时只在日志里提示，一颗粒子都没有）。复制一份来改，不动原来的"""
    path = f"{folder}/SM_{q['name']}"
    if EAL.does_asset_exist(path) and not EAL.delete_asset(path): raise ToolError(f"删不掉旧的 {path}")
    m = EAL.duplicate_asset(q["mesh"], path); m.set_editor_property("allow_cpu_access", True); n = m.get_editor_property("nanite_settings"); n.set_editor_property("enabled", False)
    m.set_editor_property("nanite_settings", n); save(m); report.touch(m); return m.get_path_name()


def build_system(folder, q, bones, material, report):
    """建一个 Niagara 系统，返回资产路径。每次整套重建，不在旧的上面叠"""
    name = "NS_" + q["name"]; path = f"{folder}/{name}"
    if EAL.does_asset_exist(path) and not EAL.delete_asset(path): raise ToolError(f"删不掉旧的 {path}（可能正被打开的序列使用）")
    s = call("CreateNiagaraSystem", AssetName=name, AssetPath=folder, TemplateSystem=ref(BASE))["refPath"]
    e = Emitter(s, call("GetSystemSummary", System=ref(s))["emitters"][0]["emitterName"]); X = P.expressions(q); I = "InitializeParticle"
    e.hlsl(EMIT, "SpawnRate", "SpawnRate", X["rate"])
    for n, v in zip(("Lifetime Min", "Lifetime Max"), q["life"]): e.num(SPAWN, I, n, v)
    for n, v in zip(("Uniform Sprite Size Min", "Uniform Sprite Size Max"), q["size"]): e.num(SPAWN, I, n, v)
    e.raw(SPAWN, I, "Color", "/Script/CoreUObject.LinearColor", dict(zip("rgba", [c * q["intensity"] for c in q["color"]] + [1.0])))
    if q["star"]: e.num(SPAWN, I, "Sprite Rotation Angle Min", 0); e.num(SPAWN, I, "Sprite Rotation Angle Max", 25)
    e.remove(SPAWN, "ShapeLocation")
    if q["kind"] == "glint":
        m = e.add(SPAWN, MODS + "Spawn/Location/StaticMeshLocation"); e.data(SPAWN, m, "Static Mesh", SourceMode="DefaultMeshOnly", DefaultMesh=ref(readable_mesh(folder, q, report)))
        e.enum(SPAWN, m, "Orientation Sampling", "Output")
    else:
        m = e.add(SPAWN, MODS + "Spawn/Location/V2/SkeletalMeshLocation")
        if q.get("bones"): e.enum(SPAWN, m, "Bone Sampling Mode", "Random (Filtered Bones)"); d = e.data(SPAWN, m, "Skeletal Mesh", FilteredBones=bones); n = len({k.lower(): v for k, v in d.items()}.get("filteredbones") or []); report.info(f"  {name}：取样骨骼 {n} 根"); assert n == len(bones), (n, len(bones))
        e.enum(SPAWN, m, "Velocity Sampling", "Apply"); e.num(SPAWN, m, "Inherit Velocity (Scale)", q["inherit"]); e.hlsl(SPAWN, m, "Sampled Position Offset", X["offset"]); e.enum(SPAWN, m, "Orientation Sampling", "Output")
    if q["speed"] > 0: e.hlsl(SPAWN, "AddVelocity", "Velocity Speed", f"{q['speed']:.2f}*(0.35+0.65*rand(1.0))"); e.num(SPAWN, "AddVelocity", "Cone Angle", 180 if q["kind"] == "release" else 70)
    else: e.remove(SPAWN, "AddVelocity")
    e.vec(UPDATE, "GravityForce", "Gravity", (0, 0, q["gravity"])); e.num(UPDATE, "Drag", "Drag", q["drag"]); e.hlsl(UPDATE, "ScaleColor", "Scale RGB", X["fade"])
    e.remove(UPDATE, "SolveForcesAndVelocity")
    if q["curl"] > 0: c = e.add(UPDATE, MODS + "Update/Forces/V2/CurlNoiseForce"); e.num(UPDATE, c, "Noise Strength", q["curl"]); e.num(UPDATE, c, "Noise Frequency", 1.2)
    e.add(UPDATE, MODS + "Solvers/SolveForcesAndVelocity")      # 求解必须在所有力之后。而且最后一定要增删一次模块：只改表达式不会重新编译（UE 5.8 实测，跑的还是模板的旧设置）
    call("SetEmitterData", Emitter=dict(system=ref(s), emitterName=e.n), EmitterData=dict(propertyValues=json.dumps(dict(bDeterminism=True, RandomSeed=int(q["seed"])))))
    call("SetRendererData", Renderer=dict(system=ref(s), emitterName=e.n, rendererIndex=0), RendererData=dict(propertyValues=json.dumps(dict(Material=ref(unreal.load_asset(material).get_path_name()), bCastShadows=False))))
    if q["warmup"] > 0: call("SetSystemData", System=ref(s), SystemData=dict(propertyValues=json.dumps(dict(WarmupTime=float(q["warmup"]), WarmupTickDelta=1 / 30))))
    a = unreal.load_asset(path); a.modify(True); save(a); report.touch(a); return path


def _spawnable(seq, q, i, rng, fr, asset, actor, report):
    b = seq.add_spawnable_from_class(unreal.NiagaraActor); b.set_display_name(f"FX_{q['name']}_{i}"); t = b.get_object_template(); c = t.get_editor_property("niagara_component"); c.set_asset(unreal.load_asset(asset))
    for tr in b.get_tracks():
        if isinstance(tr, unreal.MovieSceneSpawnTrack): b.remove_track(tr)
    s = b.add_track(unreal.MovieSceneSpawnTrack).add_section(); s.set_range(*fr); ch = s.get_all_channels()[0]; ch.set_default(False)      # 区段外面算「在场」（UE 5.8 实测），所以整条都要写明
    for f, v in ((fr[0], fr[0] >= rng[0]), (rng[0], True), (rng[1], False)):
        if fr[0] <= f < fr[1]: ch.add_key(unreal.FrameNumber(f), v)
    if actor is not None:
        k = b.add_track(unreal.MovieScene3DAttachTrack).add_section(); k.set_range(*rng); k.set_constraint_binding_id(seq.get_binding_id(bindings_for_actor(seq, actor)[0]))
    x = b.add_track(unreal.MovieScene3DTransformTrack).add_section(); x.set_range(*fr)
    for h, v in zip(x.get_all_channels(), [*q["location"], *q["rotation"], *q["scale"]] if q["kind"] == "glint" else [0.0] * 6 + [1.0] * 3): h.set_default(float(v))
    return b


def run(cfg, report, dry_run=False, save_it=False):
    items = cfg.get("particles"); seq = unreal.load_asset(cfg.require("ue.sequence"))
    if not isinstance(seq, unreal.LevelSequence): report.error(f"找不到序列 {cfg.require('ue.sequence')}"); report.raise_if_errors("粒子（计划）")
    mine = set((EAL.get_metadata_tag(seq, TAG) or "").split("|")) - {""}
    if not items and not mine: report.info("项目配置没有 [[particles]]，没有要做的粒子"); return
    if items and not ready(): report.error("引擎插件 NiagaraToolsets 没有启用：在「编辑 → 插件」里打开，或启动时加 -EnablePlugins=NiagaraToolsets,ToolsetRegistry（只在搭建粒子时需要）")
    folder = f"{cfg.require('ue.content_root')}/FX"; todo = []
    for p in items or []:
        q = P.resolve(p); a, bones = None, []
        if q["kind"] == "glint":
            if not isinstance(unreal.load_asset(q["mesh"]), unreal.StaticMesh): report.error(f"[[particles]] {q['name']}：{q['mesh']} 不是静态网格")
        else:
            a = find_actor({"label": q["actor"]}, report, f"[[particles]] {q['name']}")
            if a is not None:
                k = a.get_component_by_class(unreal.SkeletalMeshComponent)
                if k is None: report.error(f"{q['actor']} 上没有骨骼网格"); continue
                if len(bindings_for_actor(seq, a)) != 1: report.error(f"{q['actor']} 在序列里要正好有一个绑定")
                bones = P.pick_bones([str(k.get_bone_name(i)) for i in range(k.get_num_bones())], q.get("bones"))
                if not bones: report.error(f"[[particles]] {q['name']}：没有骨骼符合 {q.get('bones')}")
        todo.append((q, a, bones)); report.plan(f"{q['name']}（{q['kind']}）：{len(q['ranges'])} 段" + (f"，{len(bones)} 根骨骼" if bones else ""))
    report.raise_if_errors("粒子（计划）")
    if dry_run: return
    ensure_writable(cfg, report); close_open_sequence(report, "改粒子之前先关掉")
    with Ledger(report, "粒子") as L:
        for b in [b for b in seq.get_bindings() if str(b.get_display_name()) in mine]: remove_binding(seq, b, report)          # 先拆掉自己上次放的，资产才删得掉
        names = []
        for q, a, bones in todo:
            report.action(f"建粒子 {q['name']}")
            try: path = build_system(folder, q, bones, spark_material(folder, q, report), report)
            except (ToolError, AssertionError) as e: report.error(f"[[particles]] {q['name']}：{e}"); continue
            for i, r in enumerate(q["ranges"]): b = _spawnable(seq, q, i, r, cfg.require("timing.frame_range"), path, a, report); names.append(str(b.get_display_name())); L.created(f"{names[-1]} 绑定", lambda b=b: remove_binding(seq, b, report))
        report.raise_if_errors("粒子（执行）"); EAL.set_metadata_tag(seq, TAG, "|".join(names))
    refresh_sequencer(); report.touch(seq)
    if save_it: report.action("保存序列"); save(seq)
