"""只转换公开字段；缺失的数据保持未知。"""
import math


def _points(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("路线点必须是列表")
    result = []
    for p in value:
        if (not isinstance(p, dict) or type(p.get("platform_id")) is not int
                or isinstance(p.get("x"), bool) or not isinstance(p.get("x"), (int, float))
                or not math.isfinite(p["x"])):
            raise ValueError("路线点缺少有效平台或坐标")
        result.append(dict(p))
    return result


def route_view(combat):
    if not isinstance(combat, dict):
        raise ValueError("战斗状态必须是对象")
    if combat.get("strategy") == "sweep":
        data = combat.get("sweep") or {}
        if not isinstance(data, dict):
            raise ValueError("扫荡状态必须是对象")
        main, tower = _points(data.get("points")), _points(data.get("tower"))
        phase = data.get("phase")
        active, index = (tower, data.get("tower_index")) if phase == "tower" else (main, data.get("index"))
        if phase not in ("main", "tower"):
            index = None
    else:
        data = combat
        main, tower = _points(data.get("route")), []
        phase, active, index = "main", main, data.get("route_index")
    target = active[index] if type(index) is int and 0 <= index < len(active) else None
    return {"main": main, "tower": tower, "phase": phase, "next": target,
            "laps": data.get("laps"), "skipped": data.get("skipped"),
            "tower_runs": data.get("tower_runs")}

