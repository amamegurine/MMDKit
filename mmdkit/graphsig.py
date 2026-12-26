# mmdkit/graphsig.py — 材质图签名（纯 Python，离线可测）
#   签名 = 构图输入（材质种类 + 参数/特性 + 引用的资产路径）+ 构图代码文件内容 的 SHA-1。
#   UE 侧把签名写进材质的 Asset Metadata（标签 MMDKit.GraphSig）；下次运行签名相同就不清空重建，只更新实例参数。
#   代码文件内容也在签名里：改了构图代码 → 签名变化 → 自动重建。
#   上次编译失败的材质不会写入签名 → 下次一定重建。
import hashlib
import inspect
import os

from .cache import signature

TAG = "MMDKit.GraphSig"


def file_digest(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()
    except OSError:
        return "missing:" + os.path.basename(path)


def graph_signature(kind, payload, source_files):
    return graph_signature_digests(kind, payload, [(os.path.basename(f), file_digest(f)) for f in source_files])


def graph_signature_digests(kind, payload, named_digests):
    """Build a signature from already-computed ``(name, sha1)`` pairs.

    This also lets a newer release recognize a known older file-level signature
    without retaining or executing the old source file.
    """
    sig, _ = signature(dict(kind=kind, payload=payload, code=list(named_digests)))
    return sig


def graph_signature_objects(kind, payload, source_objects):
    """Hash only the Python objects that actually build this material graph.

    Hashing an entire command module made unrelated changes (ground tracing,
    logging, lifecycle code) invalidate every material and force a rebuild.
    ``inspect.getsource`` keeps real graph-code changes automatic while limiting
    invalidation to the builder and its shared helpers.
    """
    code = []
    for obj in source_objects:
        name = f"{getattr(obj, '__module__', '')}.{getattr(obj, '__qualname__', getattr(obj, '__name__', type(obj).__name__))}"
        try:
            source = inspect.getsource(obj).encode("utf-8")
        except (OSError, TypeError):
            source = repr(obj).encode("utf-8")
        code.append((name, hashlib.sha1(source).hexdigest()))
    return graph_signature_digests(kind, payload, code)
