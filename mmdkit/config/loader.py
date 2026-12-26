# mmdkit/config/loader.py — 项目配置 / Style Profile 的读取、继承与合并
#
# 文件格式：TOML（推荐，可写注释）或 JSON。UE 5.8 自带 Python 3.11 → 用标准库 tomllib；
#   离线在 3.10 及以下运行时退回 tomli（pip install tomli）。
#
# Style Profile 组合规则：
#   [meta] extends = ["a", "b"]   先按顺序合并 a、b（各自也可以再 extends），最后合并自身
#   项目里 [style] profiles = ["x", "y"]    多个 Profile 按顺序叠加（后面的覆盖前面的）
#   项目里 [style_overrides]               最后再覆盖（只对这个项目生效）
# 合并规则（deep_merge）：
#   字典递归合并；其他值（数字、字符串、列表）后者整体替换前者
#   键名以 "+" 结尾（TOML 里写成 "rules+" = [...]）→ 追加到同名列表末尾
#   键名以 "^" 结尾 → 插到同名列表开头（例如让局部规则优先匹配）
#   值写成字符串 "__delete__" → 删除这个键
# 字符串里的 ${a.b.c} 会替换成合并后配置里对应的值（只替换字符串，循环引用会报错）
import copy
import json
import os
import re

try:
    import tomllib as _toml            # Python 3.11+
except ImportError:                     # pragma: no cover
    try:
        import tomli as _toml
    except ImportError:
        _toml = None


class ConfigError(ValueError):
    pass


def load_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    if ext == ".toml":
        if _toml is None:
            raise ConfigError("读 TOML 需要 Python 3.11+ 或 pip install tomli")
        with open(path, "rb") as f:
            return _toml.load(f)
    raise ConfigError(f"不支持的配置格式：{path}")


def deep_merge(base, over):
    """返回新字典：over 合并进 base（不修改输入）"""
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(k, str) and k.endswith(("+", "^")) and len(k) > 1:
            key, mode = k[:-1], k[-1]
            cur = out.get(key, [])
            if not isinstance(cur, list) or not isinstance(v, list):
                raise ConfigError(f"'{k}' 只能用于列表")
            out[key] = (cur + copy.deepcopy(v)) if mode == "+" else (copy.deepcopy(v) + cur)
        elif v == "__delete__":
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _lookup(root, dotted):
    cur = root
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConfigError(f"${{{dotted}}} 引用的键不存在")
        cur = cur[part]
    return cur


_VAR = re.compile(r"\$\{([A-Za-z0-9_.\-]+)\}")


def expand_vars(root):
    """把所有字符串里的 ${a.b} 替换成 root 里的值（迭代到不再变化）"""
    def sub(v, depth=0):
        if depth > 10:
            raise ConfigError("${...} 引用嵌套过深（可能循环引用）")
        if isinstance(v, str):
            if not _VAR.search(v):
                return v
            whole = _VAR.fullmatch(v)
            if whole:                                  # 整个字符串就是一个引用 → 保留原类型
                return sub(_lookup(root, whole.group(1)), depth + 1)
            return sub(_VAR.sub(lambda m: str(_lookup(root, m.group(1))), v), depth + 1)
        if isinstance(v, dict):
            return {k: sub(x, depth) for k, x in v.items()}
        if isinstance(v, list):
            return [sub(x, depth) for x in v]
        return v
    return sub(root)


def find_profile(name, search_dirs):
    for d in search_dirs:
        for ext in (".toml", ".json"):
            p = os.path.join(d, name + ext)
            if os.path.isfile(p):
                return p
    raise ConfigError(f"找不到 Style Profile '{name}'（搜索：{search_dirs}）")


def load_style(name, search_dirs, _stack=None):
    """按名字读 Style Profile，展开 extends。返回 (合并结果, 用到的文件列表)"""
    _stack = list(_stack or [])
    if name in _stack:
        raise ConfigError("Style Profile 循环继承：" + " → ".join(_stack + [name]))
    path = find_profile(name, search_dirs)
    raw = load_file(path)
    parents = raw.get("meta", {}).get("extends", [])
    if isinstance(parents, str):
        parents = [parents]
    merged, files = {}, []
    for p in parents:
        m, f = load_style(p, search_dirs, _stack + [name])
        merged = deep_merge(merged, m); files += f
    own = copy.deepcopy(raw)
    own.setdefault("meta", {})["name"] = name
    merged = deep_merge(merged, own)
    merged["meta"]["chain"] = [x for x in (merged.get("meta", {}).get("chain", []))] + [name]
    return merged, files + [path]


class ProjectConfig:
    """project：项目配置（已展开 ${}）；style：最终合并的风格；sources：读过的文件"""
    def __init__(self, project, style, sources, root):
        self.project, self.style, self.sources, self.root = project, style, sources, root

    def get(self, dotted, default=None, section="project"):
        cur = self.project if section == "project" else self.style
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def require(self, dotted, section="project"):
        v = self.get(dotted, None, section)
        if v is None or v == "":
            raise ConfigError(f"{'项目配置' if section == 'project' else 'Style Profile'} 缺少必填项 {dotted}")
        return v


def load_project(path, style_dirs=None, extra_profiles=()):
    """读项目配置，合并它要求的 Style Profile。
    style_dirs 默认 = [项目文件夹/styles, 模板根目录/styles]"""
    path = os.path.abspath(path)
    raw = load_file(path)
    tpl_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # mmdkit/
    tpl_root = os.path.dirname(tpl_root)
    dirs = list(style_dirs or []) + [os.path.join(os.path.dirname(path), "styles"), os.path.join(tpl_root, "styles")]
    names = list(raw.get("style", {}).get("profiles", [])) + list(extra_profiles)
    if not names:
        raise ConfigError("项目配置 [style] profiles 至少要指定一个 Style Profile（模板不提供默认风格）")
    style, files = {}, []
    for n in names:
        s, f = load_style(n, dirs)
        style = deep_merge(style, s); files += f
    style = deep_merge(style, raw.get("style_overrides", {}))
    project = expand_vars(raw)
    style = expand_vars(deep_merge({"project": project}, style))
    style.pop("project", None)
    style.setdefault("meta", {})["profiles"] = names
    return ProjectConfig(project, style, [path] + files, os.path.dirname(path))
