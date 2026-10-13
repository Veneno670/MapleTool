"""本地桥接 API（D14）：仅监听 127.0.0.1，需令牌；只提供白名单操作，不执行任何外部代码。

GET  /status                       状态 JSON
GET  /pose                         定位结果（世界坐标、平台、小地图对齐信息）
GET  /perception                   自身、怪物、世界判定盒、耗时（只读）
GET  /combat/status                战斗/巡逻状态、统计、HP 告警（只读）
POST /combat/start {"approved": true} 自动战斗（非只读；需明确批准及「允许控制」）
POST /combat/stop                  停止战斗，始终允许带令牌调用
GET  /patrol/routes                当前地图的指定平台巡逻路线及校验结果（只读）
GET  /frame[?roi=x,y,w,h&overlay=1&metadata=1] PNG；overlay/metadata 使用同帧快照
POST /screenshot {"roi": [...]}    存到 .runtime/shots，返回路径
POST /actions    {"steps": [...]}  执行动作序列（需在控制台勾选「允许控制」）
POST /experiment {"steps": [...], "pre_ms", "post_ms", "fps", "roi", "label"}
POST /navigate   {"platform": N, "x": 可选}   自动导航到平台（需「允许控制」）
POST /walk_to    {"x": 世界x}                    在当前平台走到 x（需「允许控制」）
POST /stop                         急停
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cv2

from src.bridge.actions import ActionError, ExecutorBusy
from src.bridge.recorder import parse_roi

log = logging.getLogger(__name__)
MAX_BODY = 1 << 20


class LocalHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # Windows 的 SO_REUSEADDR 允许两个控制台抢同一端口，导致请求与令牌错配。
        if sys.platform == "win32":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Forbidden(Exception):
    pass


def make_handler(core, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MapleToolBridge/1"

        def log_message(self, fmt, *args):
            log.debug("bridge %s", fmt % args)

        def _send(self, code: int, body: bytes, ctype: str, headers=None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            got = self.headers.get("X-Token", "")
            return hmac.compare_digest(got.encode(), token.encode())

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ActionError("请求体过大")
            if length == 0:
                return {}
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ActionError("请求体必须是 JSON 对象")
            return data

        def _dispatch(self, method: str) -> None:
            if not self._authorized():
                self._json(401, {"error": "unauthorized"})
                return
            url = urlparse(self.path)
            try:
                if method == "GET" and url.path == "/status":
                    self._json(200, core.status())
                elif method == "GET" and url.path == "/pose":
                    self._json(200, core.pose())
                elif method == "GET" and url.path == "/perception":
                    self._json(200, core.perception_status())
                elif method == "GET" and url.path == "/combat/status":
                    self._json(200, core.combat_status())
                elif method == "GET" and url.path == "/frame":
                    query = parse_qs(url.query)
                    headers = {}
                    if query.get("overlay") == ["1"]:
                        snapshot = core.perception.latest
                        if snapshot is None:
                            self._json(503, {"error": "尚无感知结果"})
                            return
                        observation = snapshot.observation
                        pkt, img = observation.packet, snapshot.overlay()
                    elif query.get("metadata") == ["1"]:
                        observation = core.observations.latest
                        pkt = observation.packet if observation else None
                        img = pkt.image if pkt else None
                    else:
                        observation = None
                        pkt = core.capture.get_frame()
                        img = pkt.image if pkt else None
                    if pkt is None:
                        self._json(503, {"error": core.capture.last_error})
                        return
                    if observation is not None:
                        headers["X-Observation"] = json.dumps(observation.brief(), ensure_ascii=True, separators=(",", ":"))
                    roi = query.get("roi")
                    if roi:
                        x, y, w, h = parse_roi([int(v) for v in roi[0].split(",")], (img.shape[1], img.shape[0]))
                        img = img[y:y + h, x:x + w]
                    ok, buf = cv2.imencode(".png", img)
                    if not ok:
                        raise RuntimeError("PNG 编码失败")
                    self._send(200, buf.tobytes(), "image/png", headers)
                elif method == "POST" and url.path == "/screenshot":
                    body = self._body()
                    path = core.screenshot(body.get("roi"))
                    core.emit({"type": "cmd", "cmd": "screenshot", "path": str(path)})
                    self._json(200, {"path": str(path)})
                elif method == "POST" and url.path == "/stop":
                    core.emergency_stop("桥接 /stop")
                    self._json(200, {"ok": True})
                elif method == "POST" and url.path == "/combat/start":
                    body = self._body()
                    if not core.allowed or body.get('approved') is not True:
                        raise Forbidden('启动自动战斗需「允许控制」及 approved=true 明确批准')
                    kwargs = {'strategy': body['strategy']} if 'strategy' in body else {}
                    if body.get('route') is not None:
                        # 指定平台巡逻：路线名或路线对象；不带route即全图巡逻，行为不变。
                        kwargs['route'] = body['route']
                    self._json(200, core.start_combat(approved=True, **kwargs))
                elif method == "GET" and url.path == "/patrol/routes":
                    self._json(200, core.patrol_routes())
                elif method == "POST" and url.path == "/combat/stop":
                    result = core.stop_combat()
                    # 先停止，再读取有界正文；未消费正文可能使关闭连接丢失响应。
                    self._body()
                    self._json(200, result)
                elif method == "POST" and url.path in ("/navigate", "/walk_to"):
                    if not core.allowed:
                        raise Forbidden("控制台未勾选「允许控制」")
                    body = self._body()
                    core.emit({"type": "cmd", "cmd": url.path[1:], "body": body})
                    if url.path == "/navigate":
                        result = core.navigate(body["platform"], body.get("x"))
                    else:
                        result = core.walk_to(body["x"])
                    brief = {k: v for k, v in result.items() if k != "samples"}
                    core.emit({"type": "result", "cmd": url.path[1:], "result": brief})
                    self._json(200, result)
                elif method == "POST" and url.path in ("/actions", "/experiment"):
                    if not core.allowed:
                        raise Forbidden("控制台未勾选「允许控制」")
                    body = self._body()
                    core.emit({"type": "cmd", "cmd": url.path[1:], "body": body})
                    if url.path == "/actions":
                        result = core.run_actions(body.get("steps"))
                    else:
                        params = {k: body[k] for k in
                                  ("steps", "pre_ms", "post_ms", "fps", "roi", "label") if k in body}
                        result = core.run_experiment(**params)
                    core.emit({"type": "result", "cmd": url.path[1:], "result": result})
                    self._json(200, result)
                else:
                    self._json(404, {"error": "not found"})
            except Forbidden as exc:
                self._json(403, {"error": str(exc)})
            except ExecutorBusy as exc:
                self._json(409, {"error": str(exc)})
            except (ActionError, ValueError, KeyError, TypeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                log.exception("bridge error")
                self._json(500, {"error": str(exc)})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


class BridgeServer:
    def __init__(self, core, host: str, port: int, info_path: Path):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("桥接只允许监听本机地址")
        self.token = secrets.token_urlsafe(24)
        self.httpd = LocalHTTPServer((host, port), make_handler(core, self.token))
        self.httpd.daemon_threads = True
        self.host, self.port = self.httpd.server_address[:2]
        self.info_path = Path(info_path)
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True,
                                        name="BridgeServer")

    def start(self) -> None:
        self.info_path.write_text(json.dumps(
            {"url": f"http://{self.host}:{self.port}", "token": self.token}), encoding="utf-8")
        self._thread.start()
        log.info("bridge listening on %s:%s", self.host, self.port)

    def stop(self) -> None:
        self.httpd.shutdown()
        try:
            # 旧实例退出不能删除已经由新实例重写的桥接信息。
            info = json.loads(self.info_path.read_text(encoding="utf-8"))
            if info.get("token") == self.token:
                self.info_path.unlink()
        except (OSError, ValueError):
            pass
        finally:
            # 保持端口独占直到旧文件清理完，新控制台才能绑定并写入自己的信息。
            self.httpd.server_close()
