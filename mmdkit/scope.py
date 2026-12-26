# mmdkit/scope.py — 本项目「允许工具保存」的内容路径（纯 Python，离线可测）
#   UE 里的保存只针对这些路径下的脏包 + 当前关卡；其他未保存的资产只列出、不保存。


def managed_prefixes(cfg):
    """content_root、材质/实例/贴图目录、序列所在目录；统一以 / 结尾，避免 /Game/A 误匹配 /Game/AB"""
    out = []
    for k in ("ue.content_root", "ue.material_dir", "ue.instance_dir", "ue.texture_dir"):
        v = cfg.get(k)
        if v: out.append(v.rstrip("/") + "/")
    seq = cfg.get("ue.sequence")
    if seq and "/" in seq: out.append(seq.rsplit("/", 1)[0] + "/")
    return sorted(set(out))


def in_scope(package_name, prefixes):
    return any(package_name.startswith(p) for p in prefixes)


def map_package(world_path):
    """'/Game/A/L_X.L_X' → '/Game/A/L_X'"""
    return (world_path or "").split(".")[0]


def external_prefixes(map_pkg):
    """世界分区关卡的 Actor 各自存成外部包：/Game/__ExternalActors__/<地图路径去掉 /Game/>/…"""
    if not map_pkg.startswith("/"):
        return []
    mount, rest = map_pkg[1:].split("/", 1) if "/" in map_pkg[1:] else (map_pkg[1:], "")
    return [f"/{mount}/__ExternalActors__/{rest}/", f"/{mount}/__ExternalObjects__/{rest}/"]


def level_needs_save(dirty_map_packages, dirty_content_packages, map_pkg):
    """当前关卡是否真的有未保存改动：地图包本身脏，或它的世界分区外部 Actor 包脏"""
    if map_pkg in set(dirty_map_packages):
        return True
    ext = external_prefixes(map_pkg)
    return any(in_scope(p, ext) for p in dirty_content_packages)
