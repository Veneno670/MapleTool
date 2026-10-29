"""Shared HD draft catalog and selection memory; no game/backend imports."""
import json
from pathlib import Path
import uuid

from src.ui.patrol_store import PatrolStore, text_key


def remap_route(route, bundle):
    """签名不一致时按点选位置重新定位平台（与控制台 resolve_route 同一规则）。

    签名对 builder.py/model.py 的原始字节取哈希，换行符不同的 checkout 之间也会不同；
    控制台遇到这种情况按 pick 重新定位后照常执行，编辑器也应如此，而不是直接拒绝。
    返回 (路线副本, 是否重新定位)。
    """
    if route["topology_signature"] == bundle.signature:
        return route, False
    import copy
    from src.combat.patrol.route import pick_platform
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


class RenderLibrary:
    def __init__(self, paths):
        self.paths = paths
        self.store = PatrolStore(paths)
        self.selection_path = paths.checked(paths.root / "patrol_selection.json")

    def catalog(self):
        routes, errors = self.store.catalog()
        return sorted((r for r in routes if is_hd(r)), key=lambda r:(r["map_id"], r["name"])), errors

    def remember(self, route):
        state = {"version":1, "map_id":route["map_id"], "name":route["name"]} if route else {"version":1, "selected":None}
        for key in ("map_id", "name"):
            if key in state:
                text_key(state[key])
        with self.store.mutation():
            pending = self.paths.checked(self.paths.root / (uuid.uuid4().hex+".pending"))
            try:
                pending.write_text(json.dumps(state,ensure_ascii=False), encoding="utf-8")
                pending.replace(self.selection_path)
            finally:
                pending.unlink(missing_ok=True)

    def remembered(self):
        if not self.selection_path.exists():
            return None
        if self.selection_path.stat().st_size > 4096:
            raise ValueError("所选路线记录过大")
        state = json.loads(self.selection_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or type(state.get("version")) is not int or state["version"] != 1:
            raise ValueError("所选路线记录版本错误")
        if state.get("selected", "present") is None:
            return None
        return text_key(state.get("map_id")), text_key(state.get("name"))

    def source(self, route, fallback=None):
        source = route.get("editor_source")
        if source is not None:
            if not isinstance(source, dict) or source.get("version") != 1:
                raise ValueError("地图来源记录错误")
            raw = source.get("map_path")
            if not isinstance(raw, str) or not raw or len(raw) > 4096 or not Path(raw).is_absolute():
                raise ValueError("地图来源路径错误")
            return Path(raw)
        if fallback:
            return Path(fallback)
        return Path(__file__).resolve().parents[2]/"data/maps"/route["map_id"]/"map.json"

    def stamp(self, route, map_path):
        """A cheap change hint; only fresh signature validation can make a draft usable."""
        paths = [map_path, Path(__file__).resolve().parents[2]/"config/default.yaml",
                 self.store._path(route["map_id"],route["name"])]
        result = []
        for path in paths:
            stat = Path(path).stat()
            result.append((stat.st_mtime_ns, stat.st_size))
        return tuple(result)

    def prepare(self, identity, fallback=None):
        # These permitted pure modules load only when explicitly checking an HD draft.
        from src.ui.render_routes import load_bundle, generate
        from src.ui.map_media import load_scene
        route = self.store.load(*identity)
        if not is_hd(route):
            raise ValueError("不是高清离线草稿")
        path = self.source(route, fallback)
        before = self.stamp(route, path)
        bundle = load_bundle(path)
        if route["map_id"] != bundle.graph.map_id:
            raise ValueError("地图 ID 不匹配，请重新选择地图")
        stored = route
        route, remapped = remap_route(route, bundle)
        ids = [p["platform_id"] for p in route["platforms"]]
        for point in route["platforms"]:
            p = bundle.graph.platforms.get(point["platform_id"])
            if p is None or p.surface_y_at(point["pick"][0]) is None:
                raise ValueError("所选平台已不存在或点选范围不匹配")
        plan = generate(bundle.graph, ids, bundle.walk_speed, route["patrol_mode"], cfg=bundle.cfg, guard=bundle.guard,
                        anchor=route.get("anchor"))
        if not plan.closed or plan.error:
            raise ValueError(plan.error or "路线不能闭环")
        source = route.get("editor_source") or {}
        image_path = source.get("render_path") or path
        warning = ""
        try:
            image = load_scene(image_path, image_only=True)
            if source.get("render_path"):
                bounds = json.loads(path.read_text(encoding="utf-8")).get("scene", {}).get("world_bounds")
                pix, origin = image
                if bounds != [*origin, origin[0]+pix.width(), origin[1]+pix.height()]:
                    raise ValueError("Render 与地图边界不匹配")
        except (ValueError, OSError, KeyError, TypeError):
            image, warning = None, "高清图片缺失或不匹配，可在编辑器重新加载 Render"
        if before != self.stamp(stored,path) or self.store.revision(stored) != self.store.revision(self.store.load(*identity)):
            raise ValueError("校验期间地图或草稿发生变化，请重新载入")
        if remapped:
            note = "拓扑签名不同，已按点选位置重新定位平台；保存后更新签名"
            warning = f"{warning}；{note}" if warning else note
        return route, bundle, plan, image, before, warning
