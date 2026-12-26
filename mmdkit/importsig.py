# mmdkit/importsig.py — 输入指纹（纯 Python，离线可测）：用于「输入没变就不重复写」
#   不用时间戳或路径缓存：指纹 = 源文件**内容**的 SHA-1 + 影响结果的设置。内容或设置变了指纹就变。
#   UE 侧把指纹写进资产的 Asset Metadata（标签 MMDKit.InputSig）；下次运行指纹相同、资产存在，且读回的关键属性仍正确，才跳过写入。
#   指纹缺失、资产被删、读回不一致 → 一律照常写入（宁可多写，不掩盖真实变化）。
import hashlib
import json
import os

TAG = "MMDKit.InputSig"


def _digest_file(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()
    except OSError:
        return "missing"


def fingerprint(files=(), data=None):
    """files: 源文件路径列表（按内容）；data: 任意可 JSON 化的设置。返回 40 位十六进制"""
    blob = json.dumps(dict(files=[(os.path.basename(f), _digest_file(f)) for f in files], data=data),
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def text_fingerprint(text, data=None):
    return hashlib.sha1(json.dumps(dict(text=text, data=data), sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def should_skip(stored, wanted, exists, readback_ok=True):
    """是否可以跳过写入：资产存在、指纹一致、读回校验通过"""
    return bool(exists and readback_ok and stored and stored == wanted)
