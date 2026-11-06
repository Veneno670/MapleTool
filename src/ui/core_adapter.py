"""Injected ConsoleCore adapter; same-frame reads and cancellable public commands."""
from collections import deque
from concurrent.futures import Future, TimeoutError
import copy
import math
import threading
import time
import weakref
import logging

from src.ui.contracts import FrameView
from src.ui.event_mapping import normalize_event
from src.ui.interface_mapping import normalize_snapshot
from src.ui.offline import snapshot_check


def topology_view(graph):
    """Copy public graph fields without importing production implementation."""
    if graph is None:
        return {}
    return {
        "platforms": [{"id": p.id, "segments": [[s.x1,s.y1,s.x2,s.y2] for s in p.segments]}
                      for p in graph.platforms.values()],
        "ropes": [[r.x,r.y1,r.y2] for r in graph.ropes],
        "edges": [[e.source,e.target] for e in graph.edges],
    }


class CoreBackend:
    """In-process backend. The host owns core creation, shutdown and device lifetime.

    Ownership stays with the host: close detaches this consumer, never shuts down
    a shared core. Reads have a bounded wait and at most one outstanding worker.
    Python cannot interrupt a blocked core call: its daemon is discarded on exit.
    """
    def __init__(self, core, *, commands_enabled=False, timeout_s=3., event_capacity=2000,
                 clock=time.perf_counter, wall_clock=time.time, focus=None, capture_logs=False):
        if type(commands_enabled) is not bool:
            raise ValueError("命令启用标志必须为布尔值")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("采样超时必须为正数")
        if type(event_capacity) is not int or not 1 <= event_capacity <= 10000:
            raise ValueError("事件队列容量须为 1–10000")
        self.core = core
        self.read_only = not commands_enabled
        self.timeout_s = timeout_s
        self.clock, self.wall_clock = clock, wall_clock
        from src.ui.foreground import focus_status
        self.focus = focus or focus_status
        self._lock = threading.RLock()
        self._events = deque(maxlen=event_capacity)
        self.dropped_events = 0
        self._closed = False
        self._generation = 0
        self._future = None
        self._preview_lock = threading.Lock()
        # 状态快照是否附带同帧标注图（整帧复制+绘制）。独立画面拉取接管预览后界面不再用它，可关掉省 CPU
        self.snapshot_overlay = True
        self._preview_key = None
        self._preview_frame = None
        self._annotated_sample = None
        self._annotated_frame = None
        self._cancelled_through = -1
        self._resume_status = False
        ref = weakref.ref(self)

        def sink(event):
            adapter = ref()
            if adapter is not None:
                adapter._receive(event)

        self._sink = sink
        # The public API has add_sink but no remove_sink in the pinned baseline.
        self.core.add_sink(sink)
        self._log_handler=None
        if capture_logs:
            class LogHandler(logging.Handler):
                def emit(handler,record):
                    adapter=ref()
                    if adapter is not None:
                        adapter._receive({'type':record.name,'level':record.levelname,'wall_time':record.created,
                                          'message':record.getMessage(),'source':'logging'})
            self._log_handler=LogHandler()
            logging.getLogger().addHandler(self._log_handler)

    def capabilities(self):
        enabled = not self.read_only and not self._closed
        result = {key: "unavailable" for key in (
            "start_combat", "cancel_start", "patrol_routes", "navigation", "actions",
            "experiment", "reconnect", "runtime_anticheat_settings", "cancel_auto_resume")}
        for key in ("set_allowed", "stop_combat", "emergency_stop"):
            result[key] = "available" if enabled else "read_only"
        if callable(getattr(self.core,"cancel_auto_resume",None)):
            result["cancel_auto_resume"] = "available" if enabled else "read_only"
        for key, method in (("start_combat", "start_combat_request"), ("cancel_start", "cancel_start"),
                            ("patrol_routes", "patrol_routes")):
            if callable(getattr(self.core, method, None)):
                result[key] = "available" if enabled else "read_only"
        result["resume_status"] = "available" if self._resume_status and not self._closed else "unavailable"
        return result

    def readiness(self):
        caps = self.capabilities()
        blockers = [key for key in ('start_combat', 'cancel_start', 'cancel_auto_resume', 'patrol_routes', 'resume_status')
                    if caps[key] != 'available']
        return {'interface_baseline': 'm7/live-v1', 'ui_ready': not blockers,
                'read_only': self.read_only, 'capabilities': caps, 'blockers': blockers}

    def _receive(self, event):
        if not isinstance(event,dict):
            return
        with self._lock:
            if self._closed:
                return
            value = normalize_event(copy.deepcopy(event),self.wall_clock())
            if len(self._events) == self._events.maxlen:
                self.dropped_events += 1
            self._events.append(value)

    def drain_events(self, limit):
        if type(limit) is not int or limit < 0:
            raise ValueError("事件数量必须为非负整数")
        with self._lock:
            return [self._events.popleft() for _ in range(min(limit,len(self._events)))]

    def snapshot(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("真实接口适配器已关闭")
            if self._future is not None and not self._future.done():
                raise TimeoutError("上次核心采样尚未退出，暂停后续采样")
            generation = self._generation
            future = self._future = Future()

            def read():
                try:
                    future.set_result(self._read_snapshot())
                except Exception as exc:
                    future.set_exception(exc)

            threading.Thread(target=read,name="M7CoreSnapshot",daemon=True).start()
        try:
            result = future.result(timeout=self.timeout_s)
        except TimeoutError:
            self.cancel_sample()
            raise TimeoutError("真实核心采样超时；迟到快照将丢弃") from None
        with self._lock:
            if self._closed or generation != self._generation:
                raise RuntimeError("核心采样已取消，丢弃迟到快照")
            resume = (result.system.get("anticheat") or {}).get("resume")
            self._resume_status = isinstance(resume,dict) and type(resume.get("pending")) is bool
        return result

    def preview_frame(self):
        """Independent read-only raw capture; never waits for perception/status."""
        with self._preview_lock:
            with self._lock:
                if self._closed:
                    raise RuntimeError('真实接口适配器已关闭')
            packet = self.core.capture.get_frame()
            if packet is None:
                self._preview_key = self._preview_frame = None
                return None
            key = (getattr(packet, 'backend', None), packet.frame_id, packet.timestamp)
            if key != self._preview_key:
                self._preview_frame = self._packet_frame(packet)
                self._preview_key = key
            with self._lock:
                if self._closed:
                    raise RuntimeError('真实接口适配器已关闭')
            return self._preview_frame

    def annotated_frame(self):
        """Latest completed perception image, independent of the status snapshot."""
        with self._preview_lock:
            with self._lock:
                if self._closed:
                    raise RuntimeError('真实接口适配器已关闭')
            sample = self.core.perception.latest
            now = self.clock()
            if sample is None:
                return None
            packet = sample.observation.packet
            brief = sample.brief(now)
            if brief.get('frame_id') != packet.frame_id or brief.get('timestamp') != packet.timestamp:
                raise ValueError('感知状态与原图不是同一帧')
            if brief.get('stale', True) or brief.get('error') or not 0 <= now - packet.timestamp <= 1.5:
                return None
            if sample is not self._annotated_sample:
                pixels = self._overlay(sample, now)
                self._annotated_frame = self._packet_frame(packet, pixels)
                self._annotated_sample = sample
            with self._lock:
                if self._closed:
                    raise RuntimeError('真实接口适配器已关闭')
            return self._annotated_frame

    def _overlay(self, sample, now):
        """同帧标注；战斗循环给出的追怪范围等附加框一起画（没有 workspace_overlay 的旧快照照旧）。"""
        draw = getattr(sample, 'workspace_overlay', None)
        if draw is None:
            return sample.overlay(now)
        extras = None
        combat = getattr(self.core, 'combat', None)
        provider = getattr(combat, 'overlay_extras', None)
        if callable(provider):
            try:
                extras = provider()
            except Exception:
                extras = None
        return draw(now, extras) if extras else draw(now)

    def cancel_sample(self):
        with self._lock:
            self._generation += 1

    @staticmethod
    def _packet_frame(packet, overlay=None):
        if type(packet.frame_id) is not int or packet.frame_id < 0 or not math.isfinite(packet.timestamp):
            raise ValueError("核心帧编号或时间戳无效")
        if packet.image.size > 3*4*2**20:
            raise ValueError("核心帧像素数超限")
        return FrameView(packet.frame_id,packet.timestamp,packet.image,overlay,
                         packet.frame_id if overlay is not None else None)

    def _read_snapshot(self):
        status = copy.deepcopy(self.core.status())
        combat = copy.deepcopy(self.core.combat_status())
        diagnostic = copy.deepcopy(self.core.perception_status())
        if not all(isinstance(v,dict) for v in (status,combat,diagnostic)):
            raise ValueError("核心状态接口必须返回对象")
        latest = self.core.perception.latest  # Capture once; all image/pose data below use this object.
        now = self.clock()
        frame = None
        if latest is not None:
            perception = copy.deepcopy(latest.brief(now))
            packet = latest.observation.packet
            if perception.get("frame_id") != packet.frame_id or perception.get("timestamp") != packet.timestamp:
                raise ValueError("感知状态与原图不是同一帧")
            for key in ("fps","tracking_fps"):
                if key in diagnostic:
                    perception[key] = diagnostic[key]
            perception["error"] = diagnostic.get("error") or perception.get("error","")
            perception["stale"] = perception.get("stale",True) or bool(perception["error"])
            # status().pose() can be newer than latest; use the pose attached to the displayed frame.
            status["pose"] = copy.deepcopy(perception.get("pose",{}))
            overlay = None
            if not perception["stale"] and self.snapshot_overlay:
                try:
                    overlay = self._overlay(latest, now)
                except Exception as exc:
                    perception["overlay_error"] = str(exc)
            frame = self._packet_frame(packet,overlay)
        else:
            perception = dict(diagnostic,stale=True)
            packet = self.core.capture.get_frame()
            if packet is not None:
                frame = self._packet_frame(packet)
        if perception.get("stale",True):
            perception["mobs"] = []
            perception["attack"] = {"box_world":None,"box_screen":None,"in_range":[],"nearest_outside":None}
        motion = getattr(self.core,"motion",None)
        graph = getattr(motion,"graph",None)
        topology = topology_view(graph)
        status["map_error"] = getattr(self.core,"map_error","")
        # In-process M6 boxes may be tuples; the JSON-facing M7 contract uses lists.
        anticheat = status.get("anticheat")
        if isinstance(anticheat,dict):
            for key in ("target","arena_roi","dialog_bbox"):
                if isinstance(anticheat.get(key),tuple):
                    anticheat[key] = list(anticheat[key])
        if graph is not None:
            status["map_id"] = str(graph.map_id)
        status["adapter"] = {"source":"ConsoleCore", "read_only":self.read_only,
                             "start_ready":self.capabilities()['start_combat'] == 'available', "dropped_events":self.dropped_events}
        result = normalize_snapshot(status,combat,perception,topology,timestamp=now,frame=frame)
        snapshot_check({"system":result.system,"combat":result.combat,
                        "perception":result.perception,"topology":result.topology})
        return result

    def _require_commands(self):
        if self._closed:
            raise RuntimeError("真实接口适配器已关闭")
        if self.read_only:
            raise PermissionError("适配器为只读准备模式，真实命令未启用")

    def set_allowed(self, value):
        self._require_commands()
        if type(value) is not bool:
            raise ValueError("控制许可必须为布尔值")
        self.core.set_allowed(value)

    def start_combat(self, strategy, request_id, route=None):
        self._require_commands()
        if not callable(getattr(self.core, 'start_combat_request', None)):
            raise NotImplementedError('核心缺少可撤销启动接口')
        if type(request_id) is not int or request_id < 0:
            raise ValueError('启动请求编号必须为非负整数')
        def cancelled():
            with self._lock:
                return self._closed or request_id <= self._cancelled_through
        if cancelled(): return {'running': False, 'stop_reason': 'start_cancelled'}
        self.focus(self.core.status, cancelled=cancelled)
        if cancelled(): return {'running': False, 'stop_reason': 'start_cancelled'}
        return copy.deepcopy(self.core.start_combat_request(request_id, strategy=strategy, route=route))

    def cancel_start(self, request_id):
        # No start is dispatched by this adapter version. Do not call private core methods.
        if type(request_id) is not int or request_id < 0:
            raise ValueError("启动请求编号必须为非负整数")
        with self._lock:
            self._cancelled_through = max(self._cancelled_through,request_id)
        if not self.read_only and not self._closed and callable(getattr(self.core, 'cancel_start', None)):
            self.core.cancel_start(request_id)

    def stop_combat(self):
        self._require_commands()
        return copy.deepcopy(self.core.stop_combat())

    def emergency_stop(self, reason):
        self._require_commands()
        self.core.emergency_stop(reason)

    def cancel_auto_resume(self):
        self._require_commands()
        method = getattr(self.core,"cancel_auto_resume",None)
        if not callable(method):
            raise NotImplementedError("核心尚未公开 cancel_auto_resume")
        return copy.deepcopy(method())

    def list_patrol_routes(self):
        if self._closed: raise RuntimeError('真实接口适配器已关闭')
        if not callable(getattr(self.core, 'patrol_routes', None)):
            raise NotImplementedError('正式巡逻路线列表接口待对接')
        result = self.core.patrol_routes()
        if result.get('error'): raise RuntimeError(result['error'])
        return copy.deepcopy(result['routes'])

    def save_patrol_route(self, route):
        raise NotImplementedError('请在地图路线页使用高清编辑器保存路线')

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._generation += 1
            self._events.clear()
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler);self._log_handler.close()
            self._log_handler=None
        # core.shutdown() belongs to the host, not to a borrowed adapter.
