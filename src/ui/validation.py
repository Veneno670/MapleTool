"""界面侧数据校验：拓扑与状态快照的字段类型、数量检查。"""
import math
from src.ui.route_view import route_view


def number(value, field):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(field + "必须是有限数值")
    return value


def topology_check(topology):
    if not isinstance(topology, dict):
        raise ValueError("topology必须是对象")
    platforms = topology.get("platforms", [])
    ropes = topology.get("ropes", [])
    if not isinstance(platforms, list) or len(platforms) > 2000 or not isinstance(ropes, list) or len(ropes) > 2000:
        raise ValueError("地图元素类型或数量错误")
    ids = set()
    for p in platforms:
        if not isinstance(p, dict) or type(p.get("id")) is not int or p["id"] in ids:
            raise ValueError("平台id错误或重复")
        ids.add(p["id"])
        segments = p.get("segments")
        if not isinstance(segments, list) or not 1 <= len(segments) <= 1000:
            raise ValueError("平台必须有有效线段")
        for segment in segments:
            if not isinstance(segment, list) or len(segment) != 4:
                raise ValueError("线段需要四个坐标")
            for v in segment:
                number(v, "线段坐标")
            if segment[0] >= segment[2]:
                raise ValueError("线段x坐标必须递增")
    for rope in ropes:
        if not isinstance(rope, list) or len(rope) != 3:
            raise ValueError("绳梯需要三个坐标")
        for v in rope:
            number(v, "绳梯坐标")
        if rope[1] > rope[2]:
            raise ValueError("绳梯高度顺序错误")


def snapshot_check(data):
    if not isinstance(data, dict):
        raise ValueError("snapshot必须是对象")
    for key in ("system", "combat", "perception", "topology"):
        if not isinstance(data.get(key, {}), dict):
            raise ValueError(key + "必须是对象")
    system, combat, perception = (data.get(k, {}) for k in ("system", "combat", "perception"))
    for obj, fields in [(system, ("allowed", "foreground", "navigation_ready", "admin")),
                        (combat, ("running", "action_running")), (perception, ("stale", "player_found"))]:
        for key in fields:
            if obj.get(key) is not None and type(obj[key]) is not bool:
                raise ValueError(key + "必须是布尔值")
    for obj, fields in [(combat, ("last_tick_ms", "max_tick_ms", "elapsed_s")),
                        (perception, ("fps", "processing_ms", "mob_count")), (system, ("capture_fps",))]:
        for key in fields:
            if obj.get(key) is not None:
                number(obj[key], key)
    stats = combat.get("stats")
    if stats is not None:
        if not isinstance(stats, dict):
            raise ValueError("stats必须是对象或null")
        for key in ("casts", "total_kills", "avg_kills_per_minute"):
            if stats.get(key) is not None:
                number(stats[key], key)
    pose = system.get("pose")
    if pose is not None:
        if not isinstance(pose, dict) or (pose.get("ok") is not None and type(pose["ok"]) is not bool):
            raise ValueError("pose类型错误")
        for key in ("x", "feet_y"):
            if pose.get(key) is not None:
                number(pose[key], "pose." + key)
    for obj, key in [(combat, "stop_reason"), (combat, "strategy"), (perception, "error"), (system, "map_id"), (system, "map_title")]:
        if obj.get(key) is not None and not isinstance(obj[key], str):
            raise ValueError(key + "必须是文本")
    if "anticheat" in system:
        from src.ui.interface_mapping import validate_anticheat
        validate_anticheat(system["anticheat"])
    topology_check(data.get("topology", {}))
    route_view(combat)
