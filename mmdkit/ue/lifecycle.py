# mmdkit/ue/lifecycle.py — 受管 Actor / 序列绑定 / 轨道的统一生命周期（camera、lighting、post 共用）
#
# 规则（为避免一次 UE 崩溃而定）：
#   1. 类型正确的受管 Actor 优先**原地复用**：Actor 和它的 Sequencer 绑定身份保持不变，只替换本工具管理的轨道。
#   2. 替换轨道：先建新轨道并写完数据，旧轨道登记到 Ledger.on_commit，全部成功后才删除。
#   3. 必须删除 Actor 时的固定顺序（destroy_managed_actor）：
#        关闭当前打开的序列 → 子绑定的轨道 → 子绑定 → 自己绑定的轨道 → 绑定 → 销毁 Actor
#      每一步都写日志（对象路径、绑定 GUID、当前打开的序列）。
#      背景：post 步骤曾经「先销毁 Actor、再移除绑定」，之后几秒 UE 在 CoreUObject 里崩溃。首要嫌疑是 Sequencer 绑定与
#      受管 Actor 销毁的生命周期冲突，但**尚未复现、调用栈没有符号，不能确认根因**；材质重建与 Content Validation
#      仍是备选嫌疑。
#   4. 销毁后不返回、不保存任何指向该 Actor 的 Python 对象。
#   5. 同名但类型错误的对象由各步骤的 plan 阶段报错，这里不会删除它们。
#   6. 本轮新建的 Actor / 绑定 / 轨道 / Section 都登记到 Ledger，失败时按反序删除（不依赖 Undo/Transaction）。
import unreal

from .base import EAS, LSE, bindings_for_actor


def guid_str(binding):
    try:
        g = binding.get_id()
        return g.to_string() if hasattr(g, "to_string") else str(tuple(int(g.get_editor_property(k)) for k in "abcd"))
    except Exception:
        return "?"


def open_sequence_path():
    try:
        cur = LSE.get_current_level_sequence()
        return cur.get_path_name() if cur else None
    except Exception:
        return None


def refresh_sequencer():
    """让打开着的 Sequencer 重新解析绑定（没有打开序列时什么都不做）"""
    try:
        if LSE.get_current_level_sequence() is not None:
            LSE.refresh_current_level_sequence()
            LSE.force_update()
    except Exception:
        pass


def close_open_sequence(report, why):
    """删除对象前关闭 Sequencer 里打开的序列（不再依赖刷新）。返回关闭前打开的序列路径"""
    cur = open_sequence_path()
    if cur:
        report.info(f"  生命周期：关闭打开的序列 {cur}（{why}）")
        try:
            LSE.close_level_sequence()
        except Exception as e:
            report.warn(f"  关闭序列失败：{e}")
    return cur


def _children(seq, parent):
    out = []
    try:
        pid = str(parent.get_id().to_string()) if hasattr(parent.get_id(), "to_string") else None
    except Exception:
        pid = None
    for b in seq.get_bindings():
        try:
            p = b.get_parent()
            if not (p and p.is_valid()):
                continue
            if pid is not None and hasattr(p.get_id(), "to_string"):
                if p.get_id().to_string() == pid:
                    out.append(b)
            elif str(p.get_display_name()) == str(parent.get_display_name()):
                out.append(b)
        except Exception:
            pass
    return out


def remove_binding(seq, binding, report=None):
    """移除绑定：先子绑定，再轨道，再绑定本身"""
    for c in _children(seq, binding):
        if report: report.info(f"  生命周期：移除子绑定 {c.get_display_name()} GUID={guid_str(c)}（{len(c.get_tracks())} 条轨道）")
        for t in list(c.get_tracks()):
            c.remove_track(t)
        c.remove()
    if report: report.info(f"  生命周期：移除绑定 {binding.get_display_name()} GUID={guid_str(binding)}（{len(binding.get_tracks())} 条轨道）")
    for t in list(binding.get_tracks()):
        binding.remove_track(t)
    binding.remove()


def destroy_managed_actor(seq, actor, report, what):
    """安全删除受管 Actor：关闭打开的序列 → 移除轨道和绑定 → 销毁。调用方之后不得再使用 actor"""
    label, path = actor.get_actor_label(), actor.get_path_name()
    report.info(f"  生命周期：准备删除{what} {label}（{path}），当前打开的序列 {open_sequence_path()}")
    close_open_sequence(report, f"删除{what} {label} 之前")
    if seq is not None:
        for b in bindings_for_actor(seq, actor):
            remove_binding(seq, b, report)
    report.action(f"删除{what} {label}")
    EAS.destroy_actor(actor)
    report.info(f"  生命周期：已销毁 {path}")


def reuse_or_spawn(L, seq, existing, spawn, label, what, report, folder=None):
    """existing：plan 阶段找到的同名、类型正确的唯一 Actor（或 None）。返回 (actor, 是否新建)"""
    if existing is not None:
        report.info(f"{what} {label}：原地复用（Actor 与序列绑定保持不变）")
        return existing, False
    report.action(f"新建{what} {label}")
    a = spawn()
    a.set_actor_label(label)
    if folder:
        a.set_folder_path(folder)
    try: a.set_editor_property("is_spatially_loaded", False)     # 世界分区：编辑器打开关卡就加载
    except Exception: pass
    L.created(f"{what} {label}", lambda: destroy_managed_actor(seq, a, report, what))
    return a, True


def ensure_binding(L, seq, obj, report, what, parent=None):
    """返回 obj 在 seq 里唯一的绑定；没有则新建并登记。多个同名绑定 → 错误（plan 阶段应已拦截）"""
    if parent is not None:
        for c in _children(seq, parent):
            try:
                objs = LSE.get_bound_objects(seq.get_binding_id(c)) if LSE.get_current_level_sequence() == seq else []
            except Exception:
                objs = []
            if obj in objs or (not objs and len(_children(seq, parent)) == 1):
                return c
        b = seq.add_possessable(obj); b.set_parent(parent)
        L.created(f"{what} 组件绑定", lambda: remove_binding(seq, b, report))
        return b
    bs = bindings_for_actor(seq, obj) if isinstance(obj, unreal.Actor) else []
    if len(bs) == 1:
        report.info(f"  生命周期：复用绑定 {obj.get_actor_label()} GUID={guid_str(bs[0])}")
        return bs[0]
    if len(bs) > 1:
        report.error(f"{what} {obj.get_actor_label()}：序列里有 {len(bs)} 个绑定（应为 1）")
        return None
    b = seq.add_possessable(obj)
    L.created(f"{what} 绑定", lambda: remove_binding(seq, b, report))
    report.info(f"  生命周期：新建绑定 {obj.get_actor_label()} GUID={guid_str(b)}")
    return b


def replace_tracks(L, owner, is_old, make, what):
    """owner：绑定（BindingProxy）或序列本身。先 make() 建新轨道，旧轨道（is_old 为真）登记为成功后删除。返回新轨道"""
    old = [t for t in owner.get_tracks() if is_old(t)]
    remover = owner.remove_track
    t = make()
    L.created(f"{what} 新轨道", lambda: remover(t))
    for o in old:
        L.on_commit(f"删除旧的{what}轨道", lambda o=o: remover(o))
    return t


def replace_sections(L, track, what):
    """单例轨道（Camera Cuts）：保留轨道本身，新 Section 写完后再删旧 Section。返回 add_section 函数"""
    old = list(track.get_sections())
    new = []

    def add():
        s = track.add_section(); new.append(s); return s

    def undo():
        for s in new:
            track.remove_section(s)

    L.created(f"{what} 新段", undo)
    for s in old:
        L.on_commit(f"删除旧的{what}段", lambda s=s: track.remove_section(s))
    return add
