"""Offline Render map catalog and selection; no game or navigation runtime."""

import json
from pathlib import Path

MAP_NAMES = {"103000000": "废都", "103010000": "废都南方工地", "107000200": "沼泽地3"}
DEFAULT_BUNDLE_SOURCE = Path(r"E:\冒险岛online\mxdclassic\Maplestory_Classic_Data\StreamingAssets\aa\w")


def map_catalog(root):
    path = Path(root) / "tools/map_catalog.json"
    maps = dict(MAP_NAMES)
    if path.is_file():
        maps.update(json.loads(path.read_text(encoding="utf-8"))["maps"])
    return maps


def resolve_map_id(value, *, root=None):
    value = str(value).strip()
    catalog = MAP_NAMES if root is None else map_catalog(root)
    matches = []
    for map_id, name in catalog.items():
        if value in (name, f"{name} ({map_id})"):
            matches.append(map_id)
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError("地图名称重复，请使用 ID")
    if value.isascii() and value.isdecimal() and 1 <= len(value) <= 9:
        return value.zfill(9)
    raise ValueError("请选择地图名，或输入 1–9 位地图 ID")




