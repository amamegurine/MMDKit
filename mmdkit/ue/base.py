# mmdkit/ue/base.py — Unreal 公共操作（只能在 UE 编辑器的 Python 里 import）
#   - 写保护：项目 read_only 时拒绝任何写操作
#   - 场景对象定位：label / label_regex / tag / path / mesh，必须恰好命中 1 个
#   - Sequencer 绑定查找：按 Actor 找绑定，重名时报错而不是猜
#   - 资产：加载或创建、导入、保存
import re

import unreal

from ..report import FlowError
from ..scope import managed_prefixes, in_scope, map_package, external_prefixes, level_needs_save

EAS = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
EAL = unreal.EditorAssetLibrary
MEL = unreal.MaterialEditingLibrary
AT = unreal.AssetToolsHelpers.get_asset_tools()
LSE = unreal.LevelSequenceEditorBlueprintLibrary


def ensure_writable(cfg, report):
    if cfg.get("project.read_only"):
        report.error(f"项目 {cfg.get('project.name')} 是 read_only：本脚本会修改 UE 资产，已拒绝执行（可以用 Dry Run 查看计划）")
        raise FlowError("read_only 项目禁止写入")


def save_current_level(report):
    """保存包含新建/修改 Actor 的当前关卡。"""
    try:
        report.action("保存当前关卡")
        if "-unattended" in unreal.SystemLibrary.get_command_line().lower():     # 后台启动时 EditorLoadingAndSavingUtils 直接返回失败（UE 5.8 实测），要用这个
            ok = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level()
        else:
            ok = unreal.EditorLoadingAndSavingUtils.save_current_level()
    except Exception as e:
        report.error(f"保存当前关卡失败：{type(e).__name__}: {e}")
        return False
    if ok:
        report.info("已保存当前关卡")
    else:
        report.error("保存当前关卡失败")
    return bool(ok)


def save_project_dirty(cfg, report, include_level=True):
    """只保存本项目内容路径下的脏包；当前关卡（含世界分区外部 Actor 包）只在确实有未保存改动时保存。
    其他脏包只列出，不保存。替代 save_dirty_packages(True, True)：那会顺带保存用户在编辑器里其他未保存的工作。"""
    ELS = unreal.EditorLoadingAndSavingUtils
    prefixes = managed_prefixes(cfg)
    try:
        dirty = list(ELS.get_dirty_content_packages() or [])
        dirty_maps = [p.get_name() for p in (ELS.get_dirty_map_packages() or [])]
    except Exception as e:
        report.error(f"读不到未保存的包：{e}"); return False
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    mpkg = map_package(world.get_path_name() if world else "")
    ext = external_prefixes(mpkg)
    mine = [p for p in dirty if in_scope(p.get_name(), prefixes)]
    level_ext = [p for p in dirty if in_scope(p.get_name(), ext)]
    other = [p.get_name() for p in dirty if p not in mine and p not in level_ext]
    ok = True
    if mine:
        report.action(f"保存本项目的 {len(mine)} 个未保存资产（{prefixes}）")
        ok = bool(ELS.save_packages(mine, True))
        (report.info if ok else report.error)(f"保存 {len(mine)} 个资产：{'成功' if ok else '失败'}：{[p.get_name() for p in mine[:6]]}")
    else:
        report.info("本项目路径下没有未保存的资产")
    if other:
        report.warn(f"另有 {len(other)} 个不属于本项目的未保存资产，没有保存（请自行处理）：{other[:6]}")
    if include_level:
        if level_needs_save(dirty_maps, [p.get_name() for p in dirty], mpkg):
            ok = save_current_level(report) and ok
        else:
            report.info(f"当前关卡 {mpkg} 没有未保存的改动，不保存")
    return ok


def capability(report, path, what=None):
    """检查 unreal 模块里某个类/枚举成员是否存在，例如 'BlendMode.BLEND_ALPHA_COMPOSITE'。
    计划阶段调用：缺失 = 错误（在写入前就失败，而不是写到一半崩溃）"""
    obj = unreal
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            report.error(f"当前 UE 版本没有 unreal.{path}（{what or '需要的 API'}）")
            return None
    return obj


def managed_labels(cfg):
    """工具管理/依赖的对象标签：相机、风格里的灯、接地影贴花、后期盒子、角色（有标签时）"""
    out = set(cfg.get("actors.cameras", []) or [])
    for L in (cfg.style.get("lighting", {}).get("lights", []) or []):
        if L.get("label"): out.add(L["label"])
    cs = cfg.style.get("post", {}).get("contact_shadow", {})
    if cs.get("enabled"): out.add(cs.get("label", "MMDKit_ContactShadow"))
    for key in ("actors.post_volume", "actors.character"):
        v = cfg.get(key)
        if isinstance(v, dict): v = v.get("label")
        if isinstance(v, str) and v: out.add(v)
    ground = cfg.get("ground") or {}
    if ground.get("mode") == "actor":
        v = ground.get("actor")
        if isinstance(v, dict): v = v.get("label")
        if isinstance(v, str) and v: out.add(v)
    return out


def load_managed_world_partition_actors(cfg, report=None):
    """World Partition 关卡：只加载「受管对象里当前没加载」的 ActorDesc（按 label 匹配），不加载整张地图。
    普通关卡 get_actor_descs() 返回 None → 明确记录并返回 0。返回请求加载的数量"""
    from ..wp import desc_info, pick_managed
    try:
        wpl = unreal.WorldPartitionBlueprintLibrary
        descs = wpl.get_actor_descs()
        if not descs:          # 普通关卡会返回 None，而不是空数组
            if report: report.info("当前关卡不是世界分区关卡（或没有 ActorDesc）：无需加载")
            return 0
        labels = managed_labels(cfg)
        loaded_actors = list(EAS.get_all_level_actors())
        loaded = {a.get_actor_label() for a in loaded_actors}
        # ActorDesc does not expose a SkeletalMesh asset path.  A mesh-only
        # selector can find an already-loaded character, but cannot identify an
        # unloaded World Partition ActorDesc.  Stop before writing instead of
        # silently missing it and possibly creating/looking up the wrong actor.
        char_sel = cfg.get("actors.character")
        char_label = char_sel if isinstance(char_sel, str) else (char_sel.get("label") if isinstance(char_sel, dict) else None)
        if not char_label and not find_actors(char_sel, unreal.SkeletalMeshActor):
            if report:
                report.error("World Partition 关卡里的角色当前未加载，而 actors.character 没有唯一 label；"
                             "ActorDesc 不能按 Skeletal Mesh 路径筛选，请在选择器里补 label")
        guids, warns = pick_managed([desc_info(d) for d in descs], labels, loaded)
        for w in warns:
            if report: report.warn(w)
        if guids:
            wpl.load_actors(guids)
        if report: report.info(f"世界分区：共 {len(descs)} 个 ActorDesc，只请求加载受管对象 {len(guids)} 个（未加载整张地图）")
        return len(guids)
    except Exception as e:
        if report: report.warn(f"世界分区受管对象加载失败：{type(e).__name__}: {e}（受管对象若位于未加载区域，查重可能漏掉）")
        return 0


def _actor_mesh_path(a):
    if not isinstance(a, unreal.SkeletalMeshActor):
        return None
    smc = a.skeletal_mesh_component
    try:
        m = smc.get_skeletal_mesh_asset()
    except Exception:
        m = smc.get_editor_property("skeletal_mesh")
    return m.get_path_name().split(".")[0] if m else None


def find_actors(selector, cls=None):
    """返回所有匹配的 Actor（不做唯一性判断）"""
    if isinstance(selector, str):
        selector = {"label": selector}
    out = []
    for a in EAS.get_all_level_actors():
        if cls is not None and not isinstance(a, cls):
            continue
        ok = True
        if "label" in selector and a.get_actor_label() != selector["label"]: ok = False
        if ok and "label_regex" in selector and not re.search(selector["label_regex"], a.get_actor_label()): ok = False
        if ok and "tag" in selector and selector["tag"] not in [str(t) for t in a.tags]: ok = False
        if ok and "path" in selector and a.get_path_name() != selector["path"]: ok = False
        if ok and "mesh" in selector and _actor_mesh_path(a) != selector["mesh"].split(".")[0]: ok = False
        if ok:
            out.append(a)
    return out


def find_actor(selector, report, what, cls=None, required=True):
    hits = find_actors(selector, cls)
    if len(hits) == 1:
        return hits[0]
    if not hits:
        (report.error if required else report.warn)(f"{what}：找不到 {selector}")
    else:
        report.error(f"{what}：{selector} 匹配到 {len(hits)} 个（{[a.get_actor_label() for a in hits[:6]]}），请改成唯一的 label/tag")
    return None


def bindings_for_actor(seq, actor):
    """按显示名找候选绑定；有多个同名时用「打开序列后实际绑定的对象」区分"""
    cands = [b for b in seq.get_bindings() if str(b.get_display_name()) == actor.get_actor_label()]
    if len(cands) <= 1:
        return cands
    try:
        LSE.open_level_sequence(seq)
        exact = []
        for b in cands:
            objs = LSE.get_bound_objects(seq.get_binding_id(b))
            if any(o == actor for o in objs):
                exact.append(b)
        return exact
    except Exception:
        return cands


def find_binding(seq, actor, report, what):
    bs = bindings_for_actor(seq, actor)
    if len(bs) == 1:
        return bs[0]
    report.error(f"{what}：序列里 {actor.get_actor_label()} 的绑定有 {len(bs)} 个（应为 1）")
    return None


def child_bindings(seq, parent_binding):
    out = []
    for b in seq.get_bindings():
        try:
            p = b.get_parent()
            # 绑定代理对象不保证可直接比较，按显示名比较（相机标签唯一由 find_actor 保证）
            if p and p.is_valid() and str(p.get_display_name()) == str(parent_binding.get_display_name()):
                out.append(b)
        except Exception:
            pass
    return out


def ticks_per_frame(seq):
    tr, dr = seq.get_tick_resolution(), seq.get_display_rate()
    return (tr.numerator / tr.denominator) / (dr.numerator / dr.denominator)


def load_or_create(path, cls, factory, report):
    """存在就加载（类型不对报错），不存在就创建"""
    if EAL.does_asset_exist(path):
        a = unreal.load_asset(path)
        if not isinstance(a, cls):
            report.error(f"{path} 已存在但类型是 {type(a).__name__}，不是 {cls.__name__}")
            return None
        return a
    folder, name = path.rsplit("/", 1)
    report.action(f"创建 {cls.__name__} {path}")
    a = AT.create_asset(name, folder, cls, factory)
    led = getattr(report, "ledger", None)
    if led is not None and a is not None:
        led.created(f"资产 {path}", lambda: EAL.delete_asset(path))
    return a


def get_input_sig(asset):
    from ..importsig import TAG
    try:
        return EAL.get_metadata_tag(asset, TAG)
    except Exception:
        return None


def set_input_sig(asset, sig, report):
    from ..importsig import TAG
    try:
        EAL.set_metadata_tag(asset, TAG, sig)
    except Exception as e:
        report.warn(f"{asset.get_name()}：写入输入指纹失败（下次会重新写入）：{e}")


def import_files(jobs, dest_dir, report, sigs=None, verify=None, skipped_out=None):
    """jobs: [(资产名, 文件路径)]。返回 {资产名: 资产}
    sigs: {资产名: 输入指纹}（importsig.fingerprint）。资产已存在、指纹一致且 verify(名字, 资产) 为真 → 跳过导入；
    导入后写入指纹。不传 sigs 时与以前完全一样（总是导入）。被跳过的 {名字: 资产} 写进 skipped_out（若传入）"""
    from ..importsig import should_skip
    skipped = {}
    if sigs:
        todo = []
        for name, path in jobs:
            p = f"{dest_dir}/{name}"
            ex = EAL.does_asset_exist(p)
            a = unreal.load_asset(p) if ex else None
            if a is not None and should_skip(get_input_sig(a), sigs.get(name), True, verify(name, a) if verify else True):
                skipped[name] = a
            else:
                todo.append((name, path))
        if skipped:
            report.info(f"输入未变，跳过导入 {len(skipped)} 个文件（内容指纹一致且读回校验通过）")
        jobs = todo
    tasks = []
    for name, path in jobs:
        t = unreal.AssetImportTask()
        for k, v in (("filename", path), ("destination_path", dest_dir), ("destination_name", name),
                     ("automated", True), ("replace_existing", True), ("save", False)):
            t.set_editor_property(k, v)
        tasks.append(t)
    existed = {name: EAL.does_asset_exist(f"{dest_dir}/{name}") for name, _ in jobs}
    if tasks:
        report.action(f"导入 {len(tasks)} 个文件 → {dest_dir}")
        AT.import_asset_tasks(tasks)
    led = getattr(report, "ledger", None)
    if led is not None:
        for name, _ in jobs:
            if not existed[name] and EAL.does_asset_exist(f"{dest_dir}/{name}"):
                led.created(f"资产 {dest_dir}/{name}", lambda p=f"{dest_dir}/{name}": EAL.delete_asset(p))
    out = dict(skipped)
    if skipped_out is not None:
        skipped_out.update(skipped)
    for name, path in jobs:
        a = unreal.load_asset(f"{dest_dir}/{name}")
        if a is None:
            report.error(f"导入失败：{path}")
        elif sigs and name in sigs:
            set_input_sig(a, sigs[name], report)
        out[name] = a
    return out


def graph_unchanged(path, sig):
    """材质已存在且 Asset Metadata 里的构图签名与 sig 相同 → 返回该材质；否则 None"""
    from ..graphsig import TAG
    if not EAL.does_asset_exist(path):
        return None
    a = unreal.load_asset(path)
    try:
        return a if a is not None and EAL.get_metadata_tag(a, TAG) == sig else None
    except Exception:
        return None


def mark_graph(asset, sig, report):
    from ..graphsig import TAG
    try:
        report.action(f"写入构图签名并保存 {asset.get_path_name()}")
        EAL.set_metadata_tag(asset, TAG, sig); EAL.save_loaded_asset(asset, False)
        report.touch(asset)
    except Exception as e:
        report.warn(f"{asset.get_name()}：写入构图签名失败（下次会重建）：{e}")


def save(asset):
    EAL.save_loaded_asset(asset, False)


def safe_name(s):
    return re.sub(r"[^0-9A-Za-z]+", "_", s).strip("_") or "X"


def cvar_int(name):
    try:
        return unreal.SystemLibrary.get_console_variable_int_value(name)
    except Exception:
        return None


def set_prop(obj, key, value, report):
    try:
        obj.set_editor_property(key, value)
        return True
    except Exception as e:
        report.warn(f"{type(obj).__name__}.{key} 设置失败：{e}")
        return False
