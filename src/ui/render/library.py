"""编辑器载入路线时的辅助判断：是否可编辑、签名不一致时按点选重新定位。"""


def remap_route(route, bundle):
    """签名不一致时按点选位置重新定位平台（与控制台 resolve_route 同一规则）。

    签名对 builder.py/model.py 的原始字节取哈希，换行符不同的 checkout 之间也会不同；
    控制台遇到这种情况按 pick 重新定位后照常执行，编辑器也应如此，而不是直接拒绝。
    返回 (路线副本, 是否重新定位)。
    """
    if route["topology_signature"] == bundle.signature:
        return route, False
    import copy
    from src.combat.patrol.platform_plan import pick_platform
    from src.common.config import load_config
    cfg = bundle.cfg or load_config()
    remapped, ids = copy.deepcopy(route), []
    for point in remapped["platforms"]:
        pid = pick_platform(bundle.graph, point["pick"][0], point["pick"][1], cfg)
        if pid is None:
            raise ValueError(f"拓扑已变化，点选位置 {point['pick']} 无法重新定位（原 P{point['platform_id']}），请重新编辑路线")
        point["platform_id"] = pid
        ids.append(pid)
    if len(set(ids)) != len(ids):
        raise ValueError("拓扑已变化，重新定位后平台重复，请重新编辑路线")
    remapped["topology_signature"] = bundle.signature
    return remapped, True


def is_hd(route):
    """编辑器可打开并校验的路线。

    编辑器自己保存的草稿带 preview 块；控制台按路线名创建的路线没有这一块
    （P39/P50 固定平台那样），但它们同样写在正式路线目录里，必须能载入编辑。
    因此缺少 preview 时按控制台路线接受，只有明确标成非离线草稿的才排除。
    """
    preview = route.get("preview")
    if preview is None:
        return True
    return isinstance(preview, dict) and preview.get("offline") is True
