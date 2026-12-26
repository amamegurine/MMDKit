# mmdkit/ledger.py — 执行阶段的「新建登记 + 失败补偿清理 + 成功后再清理旧对象」（纯 Python，离线可测）
#
# 设计：
#   - UE 编辑器的 Undo/Transaction 不能当回滚：取消事务只是停止记录，新建/导入/已保存到磁盘的资产也撤不掉。
#   - 所以执行阶段每新建一个东西（Actor、序列绑定、轨道、资产），就登记一个「如何删掉它」的函数。
#   - 执行中途失败 → rollback()：按登记的**反序**逐个删除本轮新建的东西；单个清理失败只记错误、继续清理其余。
#   - 旧对象（要被替换掉的旧轨道、过期的受管 Actor）不在执行过程中删除，而是登记到 on_commit；
#     全部成功后 commit() 才执行，所以失败时旧状态保持原样。
#   - 原地修改已有对象的属性（例如复用的相机 filmback、贴花材质）不在回滚范围内：它们是幂等设置，重跑即可恢复。
# 用法：
#   with Ledger(report) as L:
#       a = spawn(...); L.created("Actor X", lambda: destroy(a))
#       L.on_commit("删除旧轨道", lambda: binding.remove_track(old))
#   # 正常离开 with → commit；抛异常 → rollback 后异常继续向上抛


class Ledger:
    def __init__(self, report, name="执行"):
        self.report = report
        self.name = name
        self._created = []      # [(描述, 清理函数)]
        self._commit = []       # [(描述, 函数)]
        self.state = "open"

    # —— 登记 ——
    def created(self, desc, undo):
        """登记一个本轮新建的东西，以及失败时如何删除它"""
        self._created.append((desc, undo))

    def on_commit(self, desc, fn):
        """登记一个只在全部成功后才执行的清理（删除旧对象/旧轨道）"""
        self._commit.append((desc, fn))

    @property
    def created_items(self):
        return [d for d, _ in self._created]

    @property
    def pending_commit(self):
        return [d for d, _ in self._commit]

    # —— 结束 ——
    def commit(self):
        if self.state != "open":
            return
        self.state = "committing"
        failed = []
        for desc, fn in self._commit:
            try:
                fn()
            except Exception as e:                  # 旧对象清理失败不影响新状态，但必须报告
                failed.append(f"{desc}：{type(e).__name__}: {e}")
        if failed:
            self.report.error_many(f"{self.name}：新状态已建好，但清理旧对象失败", failed, "旧对象可能残留，可手动删除或重跑本步骤")
        elif self._commit:
            self.report.info(f"{self.name}：新状态已建好，清理旧对象 {len(self._commit)} 项")
        self._created, self._commit = [], []
        self.state = "committed"

    def rollback(self, reason=""):
        if self.state != "open":
            return
        self.state = "rolling_back"
        n, failed = len(self._created), []
        for desc, undo in reversed(self._created):
            try:
                undo()
            except Exception as e:
                failed.append(f"{desc}：{type(e).__name__}: {e}")
        if n:
            self.report.warn(f"{self.name}失败{('（' + reason + '）') if reason else ''}：已按反序清理本轮新建的 {n - len(failed)}/{n} 项；旧对象保持原样")
        if failed:
            self.report.error_many(f"{self.name}：回滚时有新建对象没能删除", failed, "这些对象需要手动删除")
        self._created, self._commit = [], []        # 失败时 on_commit（删除旧对象）一律不执行
        self.state = "rolled_back"

    def __enter__(self):
        self._prev = getattr(self.report, "ledger", None)
        self.report.ledger = self          # base.load_or_create / import_files 通过 report.ledger 登记新建资产
        return self

    def __exit__(self, exc_type, exc, tb):
        self.report.ledger = self._prev
        if exc_type is None:
            self.commit()
        else:
            self.rollback(f"{exc_type.__name__}: {exc}")
        return False                                # 异常继续向上抛，由入口统一记录
