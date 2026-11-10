"""纯内存模拟后端。任何操作都不会连接游戏。"""
import copy
from collections import deque
import threading
import time
from pathlib import Path
import yaml
from src.ui.contracts import UiSnapshot, UiEvent

MAPS = {"demo-map": "林间工地 · 演示地图", "demo-tower": "阶梯高塔 · 演示地图"}
SKILLS = {"thunderbolt": "雷电术", "arrow": "方向技能"}


def defaults():
    return yaml.safe_load(Path(__file__).with_name("demo_config.yaml").read_text(encoding="utf-8"))


class DemoBackend:
    scenarios = ("no_window", "idle", "running", "focus_lost", "stale", "error")

    def __init__(self, scenario="idle", config=None, resources=None, clock=time.monotonic):
        self.config = copy.deepcopy(config or defaults())
        self.resources = resources
        self.clock = clock
        from tests.ui.fakes.resume_simulator import ResumeSimulator
        self.resume = ResumeSimulator(clock)
        self._sessions = 0
        self.patrol_store = None
        self._returning = False
        self._off_route_count = 0
        self._combat_events = deque(maxlen=20)
        self._session_id = 0
        self._route = None
        self._lock = threading.RLock()
        self._events = deque(maxlen=2000)
        self.dropped_events = 0
        self._cancelled_through = -1
        self._closed = False
        self._allowed = False
        self._running = False
        self._started = self.clock()
        self._elapsed = 0.
        self._strategy = "sweep"
        self._reason = ""
        self._m6_state = "idle"
        self._frame_id = 0
        self._frame = None
        self._event("init", message="M7 模拟后端初始化完成")
        self._event("config", message="已加载独立演示配置")
        self.map_title = resources["maps"][self.config["bot"]["map_id"]]["title"] if resources else MAPS[self.config["bot"]["map_id"]]
        self._event("map", message="已加载演示地图：" + self.map_title)
        self._event("skill", message="战斗技能：" + SKILLS.get(self.config["combat"]["skill"], self.config["combat"]["skill"]))
        self.set_scenario(scenario)

    def _event(self, kind, **payload):
        if len(self._events) == self._events.maxlen:
            self.dropped_events += 1
        self._events.append(UiEvent(time.time(), kind, dict(payload, demo=True)))

    def set_scenario(self, name):
        if name not in self.scenarios:
            raise ValueError("未知模拟场景")
        with self._lock:
            self.scenario = name
            self._m6_state = "idle"
            self.resume.cancel("切换模拟场景")
            self._route = None
            self._running = name == "running"
            self._allowed = name == "running"
            self._started, self._elapsed = self.clock(), 0.
            self._reason = "模拟感知异常" if name == "error" else ""
            title = {"idle": "待机就绪", "running": "正在巡逻", "no_window": "窗口缺失",
                     "focus_lost": "失去前台", "stale": "感知过期", "error": "感知异常"}[name]
            self._event("scenario", message="模拟场景：" + title)

    def set_allowed(self, value):
        with self._lock:
            if self._closed:
                return
            self._allowed = bool(value)
            if not value:
                self.stop_combat()
            self._event("allow", message="允许模拟控制" if value else "关闭模拟控制")

    def start_combat(self, strategy, request_id, route=None):
        with self._lock:
            self.resume.cancel("手动启动")
            if self._closed or request_id <= self._cancelled_through:
                raise RuntimeError("启动已取消")
            if strategy != "sweep":
                raise ValueError("未知策略")
            if not self._allowed or self.scenario in ("no_window", "focus_lost", "error", "stale"):
                raise RuntimeError("模拟窗口、前台、感知或控制条件未就绪")
            if self._m6_state != "idle":
                raise RuntimeError("模拟 M6 事件尚未解除")
            if self._running:
                raise RuntimeError("会话已运行")
            if route is not None:
                if strategy != "sweep" or self.patrol_store is None:
                    raise ValueError("路线仅支持 sweep 模拟")
                candidate = self.patrol_store.load(self.config["bot"]["map_id"], route)
                from src.ui.patrol_store import validate_route
                result = validate_route(candidate, self.snapshot().topology, self.config["bot"]["map_id"])
                if not result["verified"]:
                    raise ValueError(result["message"])
                self._route = candidate
            else:
                self._route = None
            self._returning = False
            self._off_route_count = 0
            self._combat_events.clear()
            self._session_id += 1
            self._strategy, self._running = strategy, True
            self._started, self._elapsed, self._reason = self.clock(), 0., ""
            self._event("session_start", message="模拟会话开始", strategy=strategy)
            return {"running": True}

    def cancel_start(self, request_id):
        with self._lock:
            self._cancelled_through = max(request_id, self._cancelled_through)

    def stop_combat(self):
        with self._lock:
            self.resume.cancel("手动停止")
            if self._running:
                self._elapsed = self.clock() - self._started
            self._running = False
            self._reason = "用户停止模拟"
            self._event("stop", message=self._reason)
            return {"running": False}

    def emergency_stop(self, reason):
        with self._lock:
            self.stop_combat()
            self._allowed = False
            self._reason = reason
            self._event("emergency", message=reason)

    def simulate_patrol_return(self, returning):
        with self._lock:
            if not self._running or not self._route:
                raise RuntimeError("请先启动模拟平台路线")
            if self._returning == returning: return
            self._returning = bool(returning)
            self._off_route_count += int(bool(returning))
            self._combat_events.append({"type": "patrol_off_route" if returning else "patrol_rejoined", "ts": self.clock(), "message": "模拟掉落，正在返回所选平台" if returning else "模拟已返回巡逻路线"})

    def capabilities(self):
        from src.ui.interface_mapping import capabilities
        return capabilities()

    def cancel_auto_resume(self):
        with self._lock:
            self.resume.cancel("本次已取消自动恢复")
            self._event("resume_cancel", message=self.resume.reason)
            return {"cancelled": True}

    def list_patrol_routes(self):
        return self.patrol_store.list(self.config["bot"]["map_id"]) if self.patrol_store else []

    def save_patrol_route(self, route):
        if not self.patrol_store:
            raise RuntimeError("路线存储未接入")
        return self.patrol_store.save(route)

    def simulate_m6(self, state):
        state = state.lower()
        if state not in ("countdown", "active", "cooldown", "idle", "disconnected"):
            raise ValueError("未知事件")
        with self._lock:
            previous = self._m6_state
            if state == previous:
                return
            self._m6_state = state
            if state in ("countdown", "active"):
                self.resume.suspend()
                if self._running:
                    self.resume.arm(self._strategy)
                    self._elapsed = self.clock() - self._started
                    self._running = False
                self._reason = "lie_detector_" + state
                if previous == "idle":
                    self._sessions += 1
            elif state == "idle":
                self.resume.on_idle()
            elif state == "disconnected":
                self.stop_combat()
            self._event("lie_detector" if state != "disconnected" else "disconnect",
                        state=state.upper(), message="模拟 M6 事件：" + state)

    def drain_events(self, limit):
        with self._lock:
            return [self._events.popleft() for _ in range(min(max(0, limit), len(self._events)))]

    def snapshot(self):
        with self._lock:
            now = self.clock()
            ready = self._allowed and self.scenario not in ("no_window", "focus_lost", "stale", "error") and self._m6_state == "idle"
            result = self.resume.tick(ready)
            if result == "resume":
                self._running, self._strategy, self._started = True, self.resume.strategy, now
                self._reason = ""
                self._event("lie_detector_resume", ok=True, strategy=self._strategy, message="模拟已按原策略恢复战斗")
            elif result == "timeout":
                self._event("lie_detector_resume", ok=False, error=self.resume.reason, message=self.resume.reason)
            elapsed = now - self._started if self._running else self._elapsed
            points = [{"platform_id": 1, "x": -600}, {"platform_id": 2, "x": 400},
                      {"platform_id": 3, "x": -100}]
            topology = {"platforms": [
                {"id": 1, "segments": [[-900, 600, 800, 600]]},
                {"id": 2, "segments": [[50, 370, 800, 320]]},
                {"id": 3, "segments": [[-800, 190, -50, 190]]},
                {"id": 4, "segments": [[-650, 410, -100, 410]]}],
                "ropes": [[250, 350, 600], [-300, 190, 410]]}
            if self.config["bot"]["map_id"] == "demo-tower":
                # 第二套纯数据演示拓扑，不读取正式地图或小地图资源。
                topology = {"platforms": [
                    {"id": 1, "segments": [[-700, 600, 700, 600]]},
                    {"id": 2, "segments": [[0, 280, 650, 280]]},
                    {"id": 3, "segments": [[-650, 0, 0, 0]]},
                    {"id": 4, "segments": [[-500, 320, -100, 320]]}],
                    "ropes": [[300, 280, 600], [-300, 0, 320]]}
            sweep = {"points": points, "tower": [{"platform_id": 4, "x": -300}],
                     "phase": "main", "index": int(elapsed / 4) % 3, "tower_index": 0,
                     "laps": int(elapsed / 12), "tower_runs": int(elapsed / 24),
                     "skipped": 0, "arrivals": int(elapsed / 4)}
            if self.resources:
                resource = self.resources["maps"][self.config["bot"]["map_id"]]
                topology = copy.deepcopy(resource["topology"])
                points = copy.deepcopy(resource["points"])
                sweep.update(points=points, tower=copy.deepcopy(resource.get("tower", [])),
                             index=int(elapsed / 4) % len(points))
            # Edges are explicit synthetic reachability, not production navigation.
            if not self.resources:
                topology["edges"] = [[1,2],[2,1],[1,3],[3,1],[1,4],[4,1]]
            if self._route:
                ids = {p["id"]:p for p in topology["platforms"]}
                route_points = []
                for chosen in self._route["platforms"]:
                    segs = ids[chosen["platform_id"]]["segments"]
                    lo,hi = chosen.get("x_range") or [min(s[0] for s in segs),max(s[2] for s in segs)]
                    route_points.extend([{"platform_id": chosen["platform_id"], "x":lo}, {"platform_id":chosen["platform_id"],"x":hi}])
                points = route_points
                sweep.update(points=points,tower=[],index=int(elapsed/4)%len(points),patrol_route={"name":self._route["name"],"platforms":self._route["platforms"],"returning":self._returning,"off_route_count":self._off_route_count,"remapped":False})
            stats = None if self.scenario == "no_window" else {
                "casts": int(elapsed / 1.2), "total_kills": int(elapsed / 2.8),
                "avg_kills_per_minute": (int(elapsed / 2.8) * 60 / elapsed if elapsed else 0)}
            pose = {"ok": self.scenario not in ("no_window", "stale", "error"),
                    "x": -600 + (elapsed * 70) % 1100, "feet_y": 600, "platform": 1}
            if self.resources or self._route:
                point = points[sweep["index"]]
                platform = next(p for p in topology["platforms"] if p["id"] == point["platform_id"])
                x = point["x"]
                a, b, c, d = next(s for s in platform["segments"] if s[0] <= x <= s[2])
                pose.update(x=x, feet_y=b+(x-a)*(d-b)/(c-a), platform=point["platform_id"])
            system = {"demo": True, "admin": True, "allowed": self._allowed,
                      "window": None if self.scenario == "no_window" else "模拟游戏窗口",
                      "foreground": self.scenario != "focus_lost", "client_size_ok": True,
                      "anticheat": {"state": self._m6_state.upper(), "active": self._m6_state in ("countdown", "active"), "sessions": self._sessions, "resume": self.resume.status(), "mouse": {"active": self._m6_state == "active", "interrupted": False, "moves": 0, "interrupt_key": "F7"}, "error": ""},
                      "m7_resume_message": self.resume.reason,
                      "navigation_ready": self.scenario not in ("no_window", "error", "stale") and self._m6_state == "idle",
                      "pose": pose, "capture_fps": 10., "map_id": self.config["bot"]["map_id"], "map_title": self.map_title}
            combat = {"running": self._running, "action_running": False,
                      "state": "运行中" if self._running else "已停止", "stop_reason": self._reason,
                      "strategy": self._strategy, "stats": stats, "events": list(self._combat_events), "session_id": self._session_id, "elapsed_s": elapsed,
                      "last_tick_ms": 8.2, "max_tick_ms": 14.6,
                      "route": points, "visited": [], "skipped": [], "route_index": sweep["index"]}
            if self._strategy == "sweep":
                combat["sweep"] = sweep
            perception = {"stale": self.scenario == "stale", "fps": 12.,
                          "processing_ms": 36.8, "error": self._reason if self.scenario == "error" else "",
                          "player_found": pose["ok"], "mob_count": 3}
            frame = self._make_frame(now, pose) if self.scenario != "no_window" and not self.resources else None
            return UiSnapshot(now, copy.deepcopy(system), copy.deepcopy(combat),
                              copy.deepcopy(perception), copy.deepcopy(topology), frame)

    def _make_frame(self, now, pose):
        if self._frame is None or now - self._frame.timestamp >= .5:
            from tests.ui.fakes.demo_scene import make_frame
            self._frame_id += 1
            self._frame = make_frame(self._frame_id, now, pose["x"])
        return self._frame

    def close(self):
        with self._lock:
            self.resume.cancel("窗口关闭")
            self._closed = True
            self._running = self._allowed = False
