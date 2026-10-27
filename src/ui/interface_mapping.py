"""M7 纯数据接口映射，不导入生产程序。"""
import copy
import math
from src.ui.contracts import UiSnapshot


def capabilities(read_only=False):
    result = {key: "simulated" for key in ("resume_status", "cancel_auto_resume", "patrol_routes")}
    result.update({key: "unavailable" for key in ("navigation", "actions", "experiment", "reconnect", "runtime_anticheat_settings")})
    if read_only:
        result = {key: "read_only" for key in result}
    return result


def validate_anticheat(value):
    if not isinstance(value, dict):
        raise ValueError("anticheat 必须是对象")
    for key in ("state", "message", "error"):
        if key in value and not isinstance(value[key], str):
            raise ValueError("anticheat."+key+" 必须是文本")
    for key in ("active",):
        if key in value and type(value[key]) is not bool: raise ValueError(key+" 必须是布尔值")
    if "sessions" in value and (type(value["sessions"]) is not int or value["sessions"]<0): raise ValueError("sessions 必须是非负整数")
    mouse = value.get("mouse", {})
    if not isinstance(mouse,dict): raise ValueError("mouse 必须是对象")
    for key in ("active", "interrupted"):
        if key in mouse and type(mouse[key]) is not bool: raise ValueError("mouse."+key+" 必须是布尔值")
    for key in ("error","interrupt_key"):
        if key in mouse and not isinstance(mouse[key],str): raise ValueError("mouse."+key+" 必须是文本")
    if "moves" in mouse and (type(mouse["moves"]) is not int or mouse["moves"]<0): raise ValueError("moves 必须是非负整数")
    for key, length in (("target",2),("arena_roi",4),("dialog_bbox",4)):
        coords=value.get(key)
        if coords is not None and (not isinstance(coords,list) or len(coords)!=length or not all(type(n) in (int,float) and math.isfinite(n) for n in coords)):
            raise ValueError(key+" 坐标错误")
    resume = value.get("resume")
    if resume is None:
        return
    if not isinstance(resume, dict):
        raise ValueError("resume 必须是对象")
    if "pending" in resume and type(resume["pending"]) is not bool:
        raise ValueError("resume.pending 必须是布尔值")
    seconds = resume.get("in_s")
    if seconds is not None and (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0):
        raise ValueError("resume.in_s 必须是非负有限秒数")
    if resume.get("strategy") is not None and not isinstance(resume["strategy"], str):
        raise ValueError("resume.strategy 必须是文本或空值")


def normalize_snapshot(status, combat, perception, topology, *, timestamp, frame=None):
    if any(not isinstance(v, dict) for v in (status, combat, perception, topology)):
        raise ValueError("状态必须是对象")
    system = copy.deepcopy(status)
    if "anticheat" in system:
        validate_anticheat(system["anticheat"])
    window = system.get("window")
    if isinstance(window, dict):
        system["foreground"] = window.get("foreground") is True
        system["client_size_ok"] = window.get("client_size_ok") is True
    else:
        system["foreground"] = False
        system["client_size_ok"] = False
    pose = system.get("pose", {})
    system["navigation_ready"] = bool(topology.get("platforms") and isinstance(pose, dict) and pose.get("ok") is True and not system.get("map_error") and not perception.get("stale", True) and system["client_size_ok"])
    system["capture_fps"] = system.get("capture", {}).get("fps") if isinstance(system.get("capture"), dict) else None
    return UiSnapshot(timestamp, system, copy.deepcopy(combat), copy.deepcopy(perception), copy.deepcopy(topology), frame)
