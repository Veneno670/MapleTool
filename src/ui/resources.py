"""离线资源目录：验证地图、路线与技能引用，不读取正式工程配置。"""
import copy
import json
from pathlib import Path
from src.ui.config_store import LOGICAL_KEYS
from src.ui.route_view import route_view


def validate_resources(data):
    from src.ui.offline import topology_check
    if not isinstance(data, dict) or data.get("schema") != "mapletool-m7-resources" or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("不支持的离线资源版本")
    maps, skills = data.get("maps"), data.get("skills")
    if not isinstance(maps, dict) or not 1 <= len(maps) <= 100:
        raise ValueError("离线资源需要1–100张地图")
    if not isinstance(skills, dict) or not 1 <= len(skills) <= 100:
        raise ValueError("离线资源需要1–100个技能")
    for key, item in [*maps.items(), *skills.items()]:
        if not isinstance(key, str) or not key or len(key) > 100 or not isinstance(item, dict):
            raise ValueError("资源标识或对象错误")
        if not isinstance(item.get("title"), str) or not 1 <= len(item["title"]) <= 100:
            raise ValueError("资源需要有效显示名称")
    for skill in skills.values():
        if skill.get("key") not in LOGICAL_KEYS:
            raise ValueError("技能引用了未知逻辑按键")
    for item in maps.values():
        topology_check(item.get("topology"))
        route = route_view({"strategy":"sweep", "sweep":item})
        if not route["main"]:
            raise ValueError("离线地图必须提供主环")
        platforms = {p["id"]:p for p in item["topology"].get("platforms", [])}
        for point in route["main"] + route["tower"]:
            p = platforms.get(point["platform_id"])
            if p is None or not any(s[0] <= point["x"] <= s[2] for s in p["segments"]):
                raise ValueError("路线点不在所引用的平台上")
    return copy.deepcopy(data)


def load_resources(path):
    path = Path(path)
    if path.stat().st_size > 8 * 2**20:
        raise ValueError("资源文件超过8MiB")
    return validate_resources(json.loads(path.read_text(encoding="utf-8")))
