# mmdkit/cache.py — 带签名的 JSON 缓存
#   签名 = 规范化 JSON（键排序、浮点保留 4 位）的 SHA-1；签名不一致 → 缓存作废
#   缓存文件里同时保存签名原文，失效时能打印出「哪个字段变了」
import hashlib
import json
import os


def _norm(v):
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


def signature(obj):
    s = json.dumps(_norm(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(s.encode("utf-8")).hexdigest(), json.loads(s)


def diff_keys(a, b, prefix=""):
    """两个签名原文的差异路径（用于提示）"""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            out += diff_keys(a.get(k), b.get(k), f"{prefix}.{k}" if prefix else k)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff_keys(x, y, f"{prefix}[{i}]")
    elif a != b:
        out.append(prefix or "(root)")
    return out


def load(path, sig_obj, report=None):
    """命中返回 data，否则 None（并在 report 里写原因）"""
    h, norm = signature(sig_obj)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            j = json.load(fh)
    except (OSError, ValueError) as e:
        if report: report.warn(f"缓存读不了（{e}），重新生成")
        return None
    if j.get("sig") == h:
        if report: report.info(f"缓存命中：{os.path.basename(path)}")
        return j.get("data")
    if report:
        report.info(f"缓存失效，变化的字段：{diff_keys(j.get('sig_src'), norm)[:8]}")
    return None


def save(path, sig_obj, data):
    h, norm = signature(sig_obj)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(dict(sig=h, sig_src=norm, data=data), fh, ensure_ascii=False)
    os.replace(tmp, path)
