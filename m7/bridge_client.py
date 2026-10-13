"""控制台桥接客户端：只做 localhost HTTP，不导入生产核心、不发送键鼠。

编辑器保存路线后，用这里的 start() 让管理员控制台按该路线启动战斗；
控制台未运行、未允许控制或未批准时，把控制台返回的原因原样交给界面显示。
"""
from dataclasses import dataclass
import json
from pathlib import Path
import urllib.error
import urllib.request


class BridgeError(RuntimeError):
    """桥接不可用或控制台拒绝请求；消息直接展示给用户。"""


@dataclass(frozen=True)
class BridgeInfo:
    url: str
    token: str


def bridge_file(root):
    return Path(root) / ".runtime" / "bridge.json"


def read_info(root) -> BridgeInfo:
    path = bridge_file(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BridgeError("控制台未运行：找不到 .runtime/bridge.json，请先启动管理员控制台") from exc
    except (OSError, ValueError) as exc:
        raise BridgeError(f"桥接信息不可读：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("url"), str) or not isinstance(data.get("token"), str):
        raise BridgeError("桥接信息格式错误，请重启控制台")
    return BridgeInfo(data["url"], data["token"])


def call(info: BridgeInfo, method, path, body=None, timeout=60.):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(info.url + path, data=data, method=method,
                                     headers={"X-Token": info.token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise BridgeError(f"连接控制台失败：{exc}") from exc


def _decode(status, raw, what):
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        payload = {}
    if status >= 400:
        reason = payload.get("error") if isinstance(payload, dict) else None
        raise BridgeError(reason or f"{what}失败（HTTP {status}）")
    return payload


def patrol_routes(root):
    """控制台当前地图能读到的路线；用于确认保存后控制台确实可用。"""
    info = read_info(root)
    status, raw = call(info, "GET", "/patrol/routes")
    return _decode(status, raw, "读取路线列表")


def start_patrol(root, route_name=None, strategy="sweep"):
    """按路线启动战斗；route_name 为 None 时是全图巡逻（不带 route）。"""
    info = read_info(root)
    body = {"approved": True, "strategy": strategy}
    if route_name is not None:
        body["route"] = route_name
    status, raw = call(info, "POST", "/combat/start", body)
    return _decode(status, raw, "启动巡逻")


def stop_patrol(root):
    info = read_info(root)
    status, raw = call(info, "POST", "/combat/stop", {})
    return _decode(status, raw, "停止巡逻")


def combat_status(root):
    info = read_info(root)
    status, raw = call(info, "GET", "/combat/status", timeout=10.)
    return _decode(status, raw, "读取战斗状态")
