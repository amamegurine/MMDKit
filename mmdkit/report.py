# mmdkit/report.py — 统一的日志 / 警告 / 错误收集
#
# 所有步骤（离线工具和 UE 脚本）都往 Report 里记：
#   info  —— 只是信息
#   warn  —— 结果可能不理想，但流程可以继续
#   error —— 结果一定不对；Report.raise_if_errors() 会让流程失败
#   error_many —— 同一类问题出现很多次时只记一条：总数 + 前几个样例 + 共同的诊断信息（不刷屏）
# 写操作分两层记录：
#   plan(msg)   —— 步骤级「将要做的修改」，Dry Run 和正式执行都会完整列出（计划阶段产生）
#   action(msg) —— 执行阶段实际发出的底层写调用（创建/导入/删除/保存等），只在正式执行时出现
# summary() 每个 Report 只输出一次；由入口（scripts/ue_run.py）统一调用，子模块不调用。
# UE 里运行时同时输出到 unreal.log / log_warning / log_error；离线时打印到终端。
import json


class FlowError(RuntimeError):
    """严重错误：中止当前流程（预检、写资产前的检查等）"""


class Report:
    def __init__(self, tag, dry_run=False):
        self.tag = tag
        self.dry_run = dry_run
        self.items = []          # (level, msg)
        self.planned = []        # 步骤级计划修改
        self.actions = []        # 实际执行的底层写调用
        self.touched = []        # 本次修改过的资产/包路径（用于限定保存范围）
        self.suppressed_plans = 0
        self.ledger = None       # 执行阶段的新建登记（mmdkit/ledger.py），由 Ledger 进入/退出时设置
        self._summarized = False
        try:
            import unreal          # noqa: F401
            self._ue = unreal
        except ImportError:
            self._ue = None

    def _emit(self, level, msg):
        line = f"[{self.tag}] {'✘ ' if level == 'error' else '⚠ ' if level == 'warn' else ''}{msg}"
        if self._ue:
            {"error": self._ue.log_error, "warn": self._ue.log_warning}.get(level, self._ue.log)(line)
        else:
            print(line)

    def info(self, msg): self.items.append(("info", msg)); self._emit("info", msg)
    def warn(self, msg): self.items.append(("warn", msg)); self._emit("warn", msg)
    def error(self, msg): self.items.append(("error", msg)); self._emit("error", msg)

    def error_many(self, title, samples, detail=None, limit=5, level="error"):
        """同类问题聚合成一条：『title：共 N 个；例：a；b；c …』，detail 是共同的诊断信息（单独一行 info）"""
        samples = list(samples)
        if not samples:
            return
        shown = "；".join(str(s) for s in samples[:limit])
        more = f" …（另有 {len(samples) - limit} 个）" if len(samples) > limit else ""
        (self.error if level == "error" else self.warn)(f"{title}：共 {len(samples)} 个；例：{shown}{more}")
        if detail:
            self.info(f"  诊断：{detail}")

    def plan(self, msg):
        """记录一条步骤级计划修改（Dry Run 时就是全部输出）。
        计划阶段已经有错误时不再列出「将会修改」（避免误以为会执行），只提示一次"""
        if self.errors:
            self.suppressed_plans += 1
            if self.suppressed_plans == 1:
                self._emit("info", "（计划阶段已有错误：后续修改项不再列出，本次不会执行任何修改）")
            return
        self.planned.append(msg)
        self._emit("info", ("[DRY RUN] 将会：" if self.dry_run else "计划：") + msg)

    def action(self, msg):
        """记录一个实际写调用。返回 True = 应该真的执行（Dry Run 时返回 False，调用方应跳过写入）"""
        if self.dry_run:
            self._emit("info", "[DRY RUN] 跳过写入：" + msg)
            return False
        self.actions.append(msg)
        self._emit("info", "执行：" + msg)
        return True

    def touch(self, obj_or_path):
        """登记本步骤修改过的资产（对象或路径），保存时只保存这些"""
        try:
            p = obj_or_path if isinstance(obj_or_path, str) else obj_or_path.get_path_name()
        except Exception:
            return
        p = p.split(".")[0]
        if p and p not in self.touched:
            self.touched.append(p)

    def merge(self, other):
        """并入子报告的条目（子报告已经输出过日志，这里不重复打印）"""
        self.items += other.items; self.planned += other.planned; self.actions += other.actions
        for p in other.touched:
            if p not in self.touched:
                self.touched.append(p)

    @property
    def errors(self): return [m for l, m in self.items if l == "error"]
    @property
    def warnings(self): return [m for l, m in self.items if l == "warn"]

    def summary(self):
        """只输出一次；重复调用直接返回同一行文字"""
        if self.dry_run:
            tail = f"计划修改 {len(self.planned)} 项（DRY RUN，未改动任何资产）"
        elif self.errors and not self.actions:
            tail = f"计划修改 {len(self.planned)} 项（因错误未执行，未改动任何资产）"
        else:
            tail = f"计划修改 {len(self.planned)} 项，实际写调用 {len(self.actions)} 次"
        body = f"完成：错误 {len(self.errors)}，警告 {len(self.warnings)}，" + tail
        s = f"[{self.tag}] " + body
        if self._summarized:
            return s
        self._summarized = True
        self._emit("error" if self.errors else "info", body)      # _emit 自己加 [tag] 前缀，这里不再重复
        for e in self.errors[:20]:
            self._emit("error", "  " + e)
        if len(self.errors) > 20:
            self._emit("error", f"  …另有 {len(self.errors) - 20} 条错误，见上文")
        return s

    def raise_if_errors(self, what="流程"):
        if self.errors:
            raise FlowError(f"{self.tag}: {what}中止，{len(self.errors)} 个严重错误：" + "；".join(self.errors[:3])
                            + ("…" if len(self.errors) > 3 else ""))

    def to_json(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(dict(tag=self.tag, dry_run=self.dry_run, items=self.items, planned=self.planned,
                           actions=self.actions, touched=self.touched), fh, ensure_ascii=False, indent=1)
