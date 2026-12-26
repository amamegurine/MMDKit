# mmdkit/wp.py — World Partition：只挑出「需要加载的受管对象」（纯 Python，可离线测试）
#   UE 5.8：WorldPartitionBlueprintLibrary.get_actor_descs() 返回 ActorDesc 数组（普通关卡为 None），
#   ActorDesc 只读，有 guid / label / native_class / is_spatially_loaded / data_layer_assets / actor_path 等，没有 tag。
#   load_actors(guids) 只加载指定 GUID。工具建的对象本身 is_spatially_loaded=False，打开关卡就会加载；
#   所以这里只处理「同名受管对象存在但没加载」的情况，不再请求加载整张地图。


def desc_info(d):
    """把 ActorDesc（或同形状对象）读成 dict；字段缺失给 None"""
    def get(name):
        try:
            return d.get_editor_property(name)
        except Exception:
            return getattr(d, name, None)
    cls = get("native_class")
    return dict(guid=get("guid"), label=str(get("label") or ""),
                cls=(getattr(cls, "get_name", lambda: str(cls))() if cls is not None else ""),
                spatial=get("is_spatially_loaded"), layers=list(get("data_layer_assets") or []))


def pick_managed(infos, labels, loaded_labels=()):
    """infos: desc_info 列表；labels: 受管对象标签；loaded_labels: 已经在关卡里能看到的标签。
    返回 (要加载的 guid 列表, 警告列表)。只挑标签在 labels 里、且当前看不到的；带 Data Layer 的给警告"""
    want, warns = set(labels), []
    guids = []
    for i in infos:
        if i["label"] not in want:
            continue
        if i["layers"]:
            warns.append(f"受管对象 {i['label']} 属于 Data Layer {[str(x) for x in i['layers']][:3]}：工具建的对象不应放进 Data Layer，请检查")
        if i["label"] in loaded_labels:
            continue
        guids.append(i["guid"])
    return guids, warns
