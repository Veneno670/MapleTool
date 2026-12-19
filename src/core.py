"""控制台核心：组装窗口、捕获、输入、存储；持有「允许控制」开关与急停。UI 与桥接都只调用这里。"""

from __future__ import annotations

import logging
import json
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from src.bridge.actions import Limits, SequenceExecutor
from src.bridge.recorder import ExperimentRecorder
from src.capture.card import RemoteScreen
from src.capture.capture import CaptureManager
from src.common.config import ROOT, runtime_dir
from src.common.images import save_png
from src.common.os_env import ProcessPerformanceGuard, is_admin
from src.common.storage import StorageManager
from src.input.input_driver import FocusGuard, InputDriver
from src.motion.controller import MotionController
from src.motion.base import MotionParams
from src.motion.navigator import Navigator
from src.motion.route_risk import RouteRisk, RouteRiskParams
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.world.localizer import Localizer
from src.world.vision_loop import VisionLoop
from src.perception.observation import ObservationStore
from src.perception.engine import PerceptionEngine, PerceptionLoop
from src.perception.mob_yolo import build_mob_detector, mob_backend
from src.combat.loop import CombatLoop
from src.anticheat.control import LieDetectorControl
from src.anticheat.detector import AntiCheatLoop, LieDetectorMonitor
from src.anticheat.mouse import MouseFollower

log = logging.getLogger(__name__)

EventSink = Callable[[dict], None]


def make_input_backend(cfg: dict):
    name = str(cfg.get("backend", "esp32")).lower()
    if name != "esp32":
        raise ValueError(f"纯双机架构仅支持硬件输入后端 input.backend: esp32，当前配置为 {name!r}")
    from src.input.esp32_hid import Esp32Hid
    return Esp32Hid.from_cfg(cfg.get("esp32", {}))


def _clear_user_pause(self) -> None:
    """手动开始/停止巡逻、急停时清除暂停键状态；写成模块函数，测试用的假核心也能走。"""
    event = getattr(self, "_user_paused", None)
    if event is not None and event.is_set():
        event.clear()
        log.info("暂停状态已清除（%s）", "手动开始/停止或急停")


class ConsoleCore(LieDetectorControl):
    def __init__(self, cfg: dict, input_backend=None):
        self.cfg = cfg
        from src.common.timings import Timings
        self.timings = Timings()
        self.runtime = runtime_dir(cfg)
        self.storage = StorageManager(
            self.runtime, int(float(cfg["runtime"]["storage_limit_gb"]) * 2**30)
        )
        self.remote = True
        self.windows = RemoteScreen(cfg, dump_dir=self.runtime / 'diagnostics' / 'card')
        self.capture = CaptureManager(cfg, self.windows)
        from src.common.stop_snapshot import StopSnapshot
        self.stop_snapshots = StopSnapshot(self.runtime/'shots'/'stops', self.capture)
        from src.common.bark import BarkNotifier
        self.bark_notifier = BarkNotifier(ROOT/'config/bark.local.json', outbox_dir=self.runtime/'bark-outbox')
        self._allow = threading.Event()   # 「允许控制」：每次启动默认关闭
        self.driver = InputDriver(cfg["input"]["keys"], input_backend or make_input_backend(cfg["input"]),
                                  gate=self._gate, exclusive=cfg["input"].get("exclusive_keys", True),
                                  overlap_s=float(cfg["combat"].get("walk_cast_release_ms", 0)) / 1000)
        self.driver.action_gap_s = float(cfg["combat"].get("cast_after_move_ms", 30)) / 1000
        self.driver.min_direction_hold_s = float(cfg["input"].get("min_direction_hold_ms", 30)) / 1000
        from src.input.humanize import HoldSampler
        self.driver.holds = HoldSampler.from_cfg(cfg["input"].get("humanize"))
        if hasattr(self.driver.backend, "on_failure"):
            self.driver.backend.on_failure = self._on_input_failure
        self.executor = SequenceExecutor(self.driver, Limits.from_cfg(cfg["bridge"]))
        self.recorder = ExperimentRecorder(
            self.capture, self.executor, self.runtime / "experiments",
            int(cfg["bridge"]["max_record_ms"]), int(cfg["bridge"]["max_record_fps"]),
        )
        self.guard = FocusGuard(self.driver, self._game_foreground,
                                cfg["input"]["focus_poll_ms"] / 1000.0)
        self._sinks: list[EventSink] = []
        self.localizer: Localizer | None = None
        self.motion: MotionController | None = None
        self.navigator: Navigator | None = None
        self.map_error = ""
        self.map_doc: dict = {}
        self.map_dir = ROOT / "data" / "maps" / str(cfg["bot"]["map_id"])
        self._map_lock = threading.Lock()
        self._map_switching = False
        self.driver.add_listener(
            lambda k, d, t: self.localizer and self.localizer.on_key(k, d, t, set(self.driver.active)))
        try:
            self._apply_map(self._load_map(str(cfg["bot"]["map_id"])))
        except (OSError, KeyError, ValueError) as exc:
            self.map_error = f"地图数据加载失败: {exc}"
            log.error(self.map_error)
        from src.minimap.identify import MapIdentifier
        from src.minimap.tracker import MinimapParams
        self.map_identifier = MapIdentifier(ROOT / "data" / "maps", MinimapParams.from_cfg(cfg["minimap"]))
        self.vision = VisionLoop(self, float(cfg.get("vision", {}).get("fps", 30)))
        self.observations = ObservationStore()
        # OpenCV 默认线程池会与小地图定位争抢 CPU；两条视觉循环各用一个工作线程。
        import cv2
        cv2.setNumThreads(int(cfg.get("perception", {}).get("opencv_threads", 1)))
        engine = PerceptionEngine(ROOT / "data/templates", self._mob_ids(self.map_doc), cfg)
        self.character_ready = bool(engine.self_tracker.ready)
        engine.timings = self.timings
        engine.on_self_observation = self._apply_visual_pose
        self.perception = PerceptionLoop(self.observations, engine,
                                        cfg.get("perception", {}).get("fps", 30),
                                        cfg.get("perception", {}).get("tracking_fps", 30))
        self.combat = CombatLoop(self, self.map_doc)
        self.perception.add_listener(self.combat.wake)

        ac = cfg.get("anticheat", {})
        from src.anticheat.media import DetectorMedia
        self.detector_media = DetectorMedia(None, self.runtime/'recordings'/'lie-detector', ac, self.emit)
        self._resume_lock = threading.RLock()
        self._resume_at = None            # 到这个时刻（perf_counter）继续被测谎暂停的会话；None = 不恢复
        self._paused_by_detector = False  # 会话已被测谎暂停
        self._announce_hold_until = None  # 出过预告、还没完成一局小游戏：暂停保持到这个时刻（perf_counter）
        sm_cfg = ac.get("mouse_smoothing") or {}
        self.mouse = MouseFollower(lambda: 0,
                                   lambda: self.allowed and self._game_foreground(),
                                   str(ac.get("interrupt_key", "F7")),
                                   self._mouse_backend(),
                                   self.runtime / "recordings" / "lie-mouse",
                                   self._lie_mouse_smoother(ac),
                                   send_hz=float(sm_cfg.get("send_hz", 120.0)))
        from src.anticheat.device import select as select_yolo_device
        from src.common.performance import yolo_device
        # 必须在创建监视器（载入模型）之前定下设备；不可用时退回自动，提示留给界面显示
        self.yolo_device, self.yolo_device_notice = select_yolo_device(yolo_device(cfg))
        self.lie_detector = LieDetectorMonitor(
            self._on_lie_detector_event, float(ac.get("idle_fps", 5)),
            float(ac.get("active_fps", 60)), bool(ac.get("dialog_sentinel", True)),
            on_track=self.mouse.follow if ac.get("auto_solve", True) else None)
        self.confirm = None
        if ac.get("auto_confirm", True):
            from src.anticheat.confirm import PassDialogConfirm
            try:
                self.confirm = PassDialogConfirm(ROOT / "data/templates/anticheat/pass_dialog.png",
                                                 self._press_esc, ac)
            except ValueError as exc:
                log.error("测谎通过弹窗自动确认不可用：%s", exc)
        self.anticheat = AntiCheatLoop(self.capture, self.lie_detector, on_tick=self._anticheat_tick,
                                      on_frame=self.detector_media.offer_frame)
        self.idle_mouse = self._make_idle_mouse(ac)
        from src.common.connection_monitor import ConnectionMonitor
        self.connection_snapshots = StopSnapshot(self.runtime/'shots'/'connection', self.capture)
        from src.common.motion_video import from_config as motion_video
        self.motion_video = motion_video(self.runtime, cfg, self.capture, self._motion_status, self.emit,
                                         busy=self._lie_detector_busy)
        if self.motion_video is not None:
            self.add_sink(self.motion_video.on_event)
        self.connection_monitor = ConnectionMonitor(
            self.capture, self.windows, self._connection_session, self._on_game_disconnected,
            ROOT/'data/templates/connection/server_connection_error.png', cfg.get('connection_monitor'))
        from src.input.hotkey import HotkeyWatcher
        self.emergency_key = str(cfg["input"].get("emergency_key", "F12"))
        self.hotkey = HotkeyWatcher(self.emergency_key, self._emergency_hotkey)
        # 暂停 / 继续巡逻：双机时键盘经 KVM 切到 PC1 按（PC1 读的是本机键盘）。
        self.pause_key = str(cfg["input"].get("pause_key", "F9") or "")
        self._user_paused = threading.Event()
        self.pause_hotkey = HotkeyWatcher(self.pause_key, self._pause_hotkey) if self.pause_key else None
        self._perf_guard = ProcessPerformanceGuard()

    # ---- 地图 ----
    @staticmethod
    def _mob_ids(map_doc: dict) -> list[str]:
        return sorted({str(life["id"]).zfill(7) for life in map_doc.get("life", []) if life.get("type") == "m"})

    def _load_map(self, map_id: str) -> dict:
        """读取地图数据并构建拓扑与定位器；耗时操作（拓扑构建可达数秒），不改动当前状态。"""
        cfg = self.cfg
        map_dir = ROOT / "data" / "maps" / map_id
        map_doc = json.loads((map_dir / "map.json").read_text(encoding="utf-8"))
        graph = load_or_build(map_dir, Physics.from_cfg(cfg["physics"]),
                              BuildParams.from_cfg(cfg["topology"]))
        localizer = Localizer(map_dir, graph, cfg)
        localizer.tracker.timings = self.timings
        return {"map_id": map_id, "dir": map_dir, "doc": map_doc, "graph": graph, "localizer": localizer}

    def _apply_map(self, loaded: dict) -> None:
        cfg = self.cfg
        self.cfg["bot"]["map_id"] = loaded["map_id"]
        self.map_dir, self.map_doc = loaded["dir"], loaded["doc"]
        self.localizer = loaded["localizer"]
        if self.motion is None:
            self.motion = MotionController(
                self.driver, lambda: self.localizer.latest if self.localizer else None, loaded["graph"],
                float(cfg["physics"]["walk_speed"]), MotionParams.from_cfg(cfg["motion"]),
                self.executor.cancel, climb_speed=float(cfg["physics"]["climb_speed"]),
                physics=Physics.from_cfg(cfg["physics"], loaded["doc"]))
            self.navigator = Navigator(self.motion)
            combat = getattr(self, "combat", None)
            if combat is not None:
                combat.attach_motion(self.motion)
        else:
            self.motion.graph = loaded["graph"]
            self.motion.phys = Physics.from_cfg(cfg["physics"], loaded["doc"])
            self.motion.reset_narrow_retries()
            self.navigator.penalty.clear()
            self.navigator._failed.clear()
        self.navigator.risk = RouteRisk(loaded["graph"], loaded["doc"],
                                        RouteRiskParams.from_cfg(cfg.get("route_risk")),
                                        live_mobs=lambda: self._route_live_mobs())
        self.map_error = ""

    def _maybe_switch_map(self, frame) -> None:
        """VisionLoop 在定位失败时调用：识别小地图属于哪张已导入地图，确认后在后台切换。"""
        with self._map_lock:
            if self._map_switching:
                return
        if self.combat.running:
            return   # 巡逻中不换图：定位丢失交给会话自身的超时停止
        match = self.map_identifier.identify(frame)
        threshold = float(self.cfg["minimap"]["match_threshold"])
        current = str(self.cfg["bot"]["map_id"])
        if (match.map_id is None or match.map_id == current and self.localizer is not None
                or match.score < threshold or match.score - match.runner_up < 0.2):
            self._map_candidate = None
            return
        # 连续两次识别为同一地图才切换，避免过图黑屏/加载画面的瞬时误判
        if getattr(self, "_map_candidate", None) != match.map_id:
            self._map_candidate = match.map_id
            return
        self._map_candidate = None
        with self._map_lock:
            self._map_switching = True
        threading.Thread(target=self._switch_map, args=(match.map_id, match.score),
                         name="MapSwitch", daemon=True).start()

    def _switch_map(self, map_id: str, score: float) -> None:
        previous = str(self.cfg["bot"]["map_id"])
        try:
            loaded = self._load_map(map_id)
            mobs = build_mob_detector(ROOT / "data/templates" / "mobs", self._mob_ids(loaded["doc"]),
                                      {**self.cfg.get("perception", {}).get("mobs", {}),
                                       "exclude": self.cfg.get("perception", {}).get("exclude", [])},
                                      map_id=map_id)
            # 巡逻会话与导航动作都持有执行锁；拿到锁即保证没有动作在用旧地图
            if not self.executor._busy.acquire(blocking=False):
                log.info("巡逻/动作进行中，暂不切换到地图 %s", map_id)
                return
            try:
                if self.combat.running:
                    return
                self._apply_map(loaded)
                self.combat.map_doc = loaded["doc"]
                engine = self.perception.engine
                engine.replace_mobs(mobs)
            finally:
                self.executor._busy.release()
            log.warning("识别到当前地图 %s（对齐分数 %.3f），已从 %s 切换", map_id, score, previous)
            self.emit({"type": "map_changed", "map_id": map_id, "previous": previous,
                       "score": round(score, 3)})
        except Exception as exc:
            log.exception("切换到地图 %s 失败", map_id)
            self.emit({"type": "map_changed", "map_id": map_id, "previous": previous,
                       "error": str(exc)})
        finally:
            with self._map_lock:
                self._map_switching = False


    # ---- 状态 ----
    def _game_foreground(self) -> bool:
        return self.windows.foreground()

    def _gate(self) -> bool:
        executor = getattr(self, 'executor', None)
        return (self._allow.is_set() and self._input_ready() and self._game_foreground()
                and not (executor and executor.cancel.is_set()))

    def _input_ready(self) -> bool:
        return getattr(self.driver.backend, "ready", True)

    @property
    def allowed(self) -> bool:
        return self._allow.is_set()

    def set_allowed(self, value: bool) -> None:
        if value:
            ensure_ready = getattr(self.driver.backend, "ensure_ready", None)
            if ensure_ready:
                ensure_ready()
            self.executor.cancel.clear()
            self._allow.set()
        else:
            self._allow.clear()
            self.emergency_stop("关闭允许控制")
        self.emit({"type": "allow", "value": value})

    def _on_input_failure(self, reason: str) -> None:
        self._allow.clear()
        self.emergency_stop(f"硬件输入失效：{reason}")
        self.emit({"type": "allow", "value": False, "reason": reason})


    def emergency_stop(self, reason: str = "急停") -> None:
        # Close the input gate and release keys before waiting for session locks.
        self.executor.cancel.set()
        self.driver.release_all()
        _clear_user_pause(self)
        if hasattr(self, '_resume_lock'):
            self._cancel_lie_detector_resume()
            self.mouse.interrupt(reason)
        if hasattr(self, 'combat'):
            self.combat.stop_session(reason, emergency=True)
        self.executor.cancel.set()
        self.driver.release_all()
        self.emit({"type": "stop", "reason": reason})
        log.warning("emergency stop: %s", reason)

    def _connection_session(self):
        with self.combat._lock:
            return self.combat._start_generation if self.allowed and self.combat.running else None

    def _on_game_disconnected(self, session, match, packet) -> bool:
        # Same lock order as the auto-resume path; reject results from earlier sessions.
        with self._resume_lock, self.combat._lock:
            if not self.allowed or not self.combat.running or self.combat._start_generation != session:
                return False
            self._allow.clear()
            self.emergency_stop('game_disconnected')
            self.emit({'type': 'allow', 'value': False, 'reason': 'game_disconnected'})
        # Persist the frame that actually matched, even if capture has since advanced.
        evidence = self.connection_snapshots.save('game_disconnected', packet=packet)
        self.emit({'type': 'game_disconnected', **match, 'evidence': evidence,
                   'message': '检测到游戏掉线弹窗，已停止巡逻并关闭允许控制'})
        log.warning('游戏掉线已确认：%s', json.dumps(dict(match, evidence=evidence), ensure_ascii=False))
        return True

    def _emergency_hotkey(self) -> None:
        """全局急停：立即松键、停止巡逻并关闭「允许控制」，需重新勾选才能再启动。"""
        reason = f"{self.emergency_key} 急停"
        self._allow.clear()
        self.emergency_stop(reason)
        self.emit({"type": "allow", "value": False, "reason": reason})

    @property
    def user_paused(self) -> bool:
        event = getattr(self, "_user_paused", None)
        return bool(event and event.is_set())

    def _pause_hotkey(self) -> None:
        """暂停 / 继续巡逻（按一下切换）。暂停同失焦暂停：松键、路线进度保留，但不限时长。
        没在巡逻时按下不起作用，免得下次开始巡逻时莫名其妙停着。"""
        key = self.pause_key
        if self._user_paused.is_set():
            self._user_paused.clear()
            log.warning("%s 继续巡逻", key)
            self.emit({"type": "user_pause", "value": False, "message": f"{key} 继续巡逻"})
        elif self.combat.running:
            self._user_paused.set()
            log.warning("%s 暂停巡逻", key)
            self.emit({"type": "user_pause", "value": True, "message": f"{key} 暂停巡逻，再按一次继续"})
        else:
            log.info("%s 暂停：当前没有在巡逻，不起作用", key)
            self.emit({"type": "user_pause", "value": False, "message": f"当前没有在巡逻，{key} 不起作用"})

    def performance_state(self) -> dict:
        """各模块此刻实际生效的性能设置：读模块自身的状态，不读配置。
        用来核对「界面里选了、文件里写了、模块是不是真的按它跑」（工具记录 → 性能档位 的「实际生效」）。"""
        from src.common.performance import tier_id, yolo_device
        engine = getattr(self.perception, 'engine', None)
        detector = getattr(getattr(getattr(self.lie_detector, 'sm', None), 'tracker', None), 'detector', None)
        video = getattr(self, 'motion_video', None)
        return {
            'tier': tier_id(self.cfg),
            'detection_fps': round(1/self.perception.detection_period, 1),
            'tracking_fps': round(1/self.perception.period, 1),
            'localization_fps': round(1/self.vision.period, 1),
            'preview_fps': self.cfg.get('preview', {}).get('fps'),      # 预览由界面按这个值刷新
            'collectors': {
                'mob_tracks': bool(getattr(self.perception, 'mob_tracks', False)),
                'motion_video': video is not None,
                'motion_video_fps': None if video is None else video.fps},
            'yolo_device': {'requested': yolo_device(self.cfg), 'selected': self.yolo_device,
                            'actual': getattr(detector, 'device', None), 'notice': self.yolo_device_notice},
            'mob_accelerator': {'requested': str(self.cfg.get('perception', {}).get('mobs', {}).get('accelerator', 'cpu')),
                                'actual': getattr(getattr(engine, 'mobs', None), 'accelerator', None)},
            'mob_backend': {'requested': str(self.cfg.get('perception', {}).get('mobs', {}).get('backend', 'template')),
                            'actual': mob_backend(getattr(engine, 'mobs', None)),
                            'device': getattr(getattr(engine, 'mobs', None), 'device', None)}}

    def status(self) -> dict:
        from src.common.logging_setup import retention_status
        info = self.capture.window_info(force=True)
        storage_bytes = self.storage.cached_usage_bytes()
        return {
            "admin": is_admin(),
            "allowed": self.allowed,
            "performance": self.performance_state(),
            "window": None if info is None else {
                "hwnd": info.hwnd, "title": info.title, "class": info.class_name,
                "client": info.client, "frame": info.frame, "window": info.window,
                "dpi": info.dpi, "minimized": info.minimized, "foreground": info.foreground,
                "client_size_ok": self.windows.size_ok(info),
            },
            "capture": {"backend": self.capture.backend_name, "fps": round(self.capture.fps, 1),
                        "last_error": self.capture.last_error,
                        "remote": self.windows.status()},
            "connection_monitor": {"enabled": self.cfg.get('connection_monitor', {}).get('enabled', True),
                                   "error": self.connection_monitor.last_error},
            "input": {"active": sorted(self.driver.active), "facing": self.driver.facing,
                      "keys": self.driver.keymap,
                      "device": (self.driver.backend.status() if hasattr(self.driver.backend, "status")
                                 else {"backend": "sendinput", "ready": True})},
            "storage_mb": round(storage_bytes / 2**20, 1) if storage_bytes is not None else None,
            "vision_fps": round(self.vision.fps, 1),
            "pose": self.pose(),
            "perception": {"fps": round(self.perception.fps, 1), "error": self.perception.last_error},
            "anticheat": dict(self.lie_detector.status(), error=self.anticheat.last_error,
                              mouse=self.mouse.status(), resume=self.resume_status(),
                              enabled=self.cfg.get('anticheat',{}).get('enabled',True)),
            "timings": self.timings.summary(),
            "emergency_key": self.emergency_key,
            "pause_key": getattr(self, "pause_key", ""),
            "user_paused": self.user_paused,
            "character": self.cfg.get('character',{}),
            "character_ready":self.character_ready,
            "diagnostics": self.run_diagnostics.status() if getattr(self, 'run_diagnostics', None) else None,
            "log_storage": retention_status(),
        }

    def _route_live_mobs(self) -> list:
        """导航规划那一刻画面里的活怪（只用来估计路上有没有怪）。"""
        from src.combat.targeting import live_mobs
        return live_mobs(self.perception_status())

    def perception_status(self) -> dict:
        latest = self.perception.latest
        result = latest.brief() if latest else {"ready": False, "error": self.perception.last_error}
        result["fps"] = round(self.perception.fps, 1)
        result["tracking_fps"] = round(self.perception.tracking_fps, 1)
        result["error"] = self.perception.last_error
        return result

    def start_combat(self, approved=False, strategy=None, route=None) -> dict:
        self._cancel_lie_detector_resume()
        _clear_user_pause(self)
        return self.combat.start_session(approved, strategy=strategy, route=route)

    def start_combat_request(self, request_id: int, *, strategy=None, route=None) -> dict:
        # Reservation and commit share the loop's lock/generation with stop_session.
        # Do not hold the resume lock while preparing a route.
        _clear_user_pause(self)
        return self.combat.start_session(True, strategy=strategy, route=route, request_id=request_id)

    def cancel_start(self, request_id: int) -> None:
        self.combat.cancel_start(request_id)

    def patrol_routes(self) -> dict:
        """只读列出当前地图的指定平台巡逻路线及校验结果。"""
        from src.combat.patrol.route import list_routes
        map_id = str(self.cfg["bot"]["map_id"])
        if self.motion is None:
            return {"map_id": map_id, "routes": [], "error": self.map_error}
        combat = self.combat
        routes = list_routes(combat._routes_directory(), self.motion.graph, map_id,
                             combat._topology_signature(), self.cfg, combat.edge_guard_context())
        return {"map_id": map_id, "directory": str(combat._routes_directory()), "routes": routes}

    def stop_combat(self) -> dict:
        self.cancel_auto_resume()
        _clear_user_pause(self)
        return self.combat.stop_session()

    def combat_status(self) -> dict:
        return self.combat.status()

    def pose(self) -> dict:
        if self.localizer is None:
            return {"ok": False, "reason": self.map_error}
        latest = self.localizer.latest
        return latest.brief() if latest else {"ok": False, "reason": "尚无定位结果"}

    # ---- 事件 ----
    def add_sink(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def emit(self, event: dict) -> None:
        notifier = getattr(self, 'bark_notifier', None)
        if notifier is not None:
            try:
                notifier.submit(event, character=self.cfg.get('character', {}).get('name', ''),
                                map_id=self.cfg.get('bot', {}).get('map_id', ''))
            except Exception:
                log.warning('无法排队发送 Bark 通知')
        snapshots = getattr(self, 'stop_snapshots', None)
        if snapshots is not None and (event.get('kind') == 'session_stop' or event.get('type') == 'stop'):
            evidence = snapshots.save(event.get('reason', 'unknown'), followup=event.get('type') == 'stop')
            if evidence is not None:
                event = dict(event, stop_snapshot=evidence)
        event = {"ts": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                 "wall_time": time.time(), **event}
        diagnostics = getattr(self, 'run_diagnostics', None)
        if diagnostics is not None:
            diagnostics.offer('event', event)
        for sink in self._sinks:
            try:
                sink(event)
            except Exception:
                log.exception("event sink failed")

    # ---- 操作 ----
    def screenshot(self, roi=None) -> Path:
        pkt = self.capture.get_frame()
        if pkt is None:
            raise RuntimeError(self.capture.last_error or "无法取帧")
        img = pkt.image
        if roi:
            x, y, w, h = roi
            img = img[y:y + h, x:x + w]
        shots = self.runtime / "shots"
        shots.mkdir(exist_ok=True)
        path = shots / f"{datetime.now():%Y%m%d-%H%M%S-%f}.png"
        save_png(path, img)
        self.storage.prune()
        return path

    def run_actions(self, steps) -> dict:
        result = self.executor.run(steps)
        return result

    def _with_control(self, fn):
        """导航/走位与动作序列共用同一把控制锁，互斥执行。"""
        if self.navigator is None:
            raise RuntimeError(self.map_error or "导航未初始化")
        if not self.executor._busy.acquire(blocking=False):
            from src.bridge.actions import ExecutorBusy
            raise ExecutorBusy("已有动作在执行")
        self.executor.cancel.clear()
        try:
            return fn()
        finally:
            getattr(self.driver, "release_soft", self.driver.release_all)()
            self.executor._busy.release()

    def navigate(self, platform: int, x: float | None = None) -> dict:
        return self._with_control(lambda: self.navigator.navigate(int(platform), x).to_dict())

    def walk_to(self, x: float) -> dict:
        def run():
            ok = self.motion.walk_to_x(float(x))
            return {"ok": ok, "pose": self.pose(), "samples": self.motion.samples}
        return self._with_control(run)

    def run_experiment(self, **kwargs) -> dict:
        result = self.recorder.run(**kwargs)
        self.storage.prune()
        return result

    def start(self) -> None:
        perf_state = self._perf_guard.acquire()
        log.info('系统性能保护：%s', perf_state)
        if self.cfg.get('diagnostics', {}).get('enabled', True):
            from src.common.logging_setup import current_run_directory, retention_status
            from src.common.run_diagnostics import RunDiagnostics, run_metadata
            diagnostics_cfg = self.cfg.get('diagnostics', {})
            self.run_diagnostics = RunDiagnostics(current_run_directory(self.runtime), run_metadata(self),
                                                  heartbeat=self._diagnostic_health,
                                                  storage_status=retention_status,
                                                  frame_sample_hz=float(diagnostics_cfg.get('frame_sample_hz', 0)),
                                                  detail_sample_hz=float(diagnostics_cfg.get('detail_sample_hz', 0)))
            self.perception.diagnostics = self.run_diagnostics
            self.perception.mob_tracks = bool(diagnostics_cfg.get('mob_tracks', False))
        log.info('性能设置实际生效：%s', self.performance_state())
        self.bark_notifier.start()
        self.guard.start()
        self.vision.start()
        self.perception.start()
        self.combat.start()
        if self.cfg.get('connection_monitor', {}).get('enabled', True):
            self.connection_monitor.start()
        if self.cfg.get('anticheat',{}).get('enabled',True): self.anticheat.start()
        if getattr(self, 'motion_video', None) is not None:
            self.motion_video.start()
        self.hotkey.start()
        if getattr(self, "pause_hotkey", None) is not None:
            self.pause_hotkey.start()
        if getattr(self, "idle_mouse", None) is not None:
            self.idle_mouse.start()
        self.windows.info()
        log.info("core started, admin=%s", is_admin())
        log.info("[识别器] %s", self.localization_summary())


    def _motion_status(self):
        """留证录像只读现有状态：会话是否在跑、当前按键、小地图位置、人物识别结果。"""
        combat = getattr(self, 'combat', None)
        snapshot = self.perception.latest
        pose = snapshot.observation.pose if snapshot is not None else None
        me = snapshot.self_obs if snapshot is not None else None
        return {'running': bool(combat is not None and combat.running and not combat.paused),
                'keys': frozenset(self.driver.active),
                'x': pose.raw_x if pose is not None and pose.ok else None,
                'platform': pose.platform_id if pose is not None else None,
                'self_position': me.position if me is not None else None,
                'self_reason': me.reason if me is not None else None}

    def _diagnostic_health(self):
        """Read existing state only; do not capture frames or run recognizers."""
        import shutil
        from src.common.logging_setup import retention_status, writer_status
        import psutil
        process = getattr(self, '_diagnostic_process', None)
        if process is None:
            self._diagnostic_process = process = psutil.Process()
        engine = getattr(self.perception, 'engine', None)
        self_tracker = getattr(engine, 'self_tracker', None)
        mobs_det = getattr(engine, 'mobs', None)
        im = getattr(self, 'idle_mouse', None)
        cc = getattr(im, 'check', None) if im is not None else None
        eff_det_period = (self.perception._effective_detection_period()
                          if hasattr(self.perception, '_effective_detection_period') else self.perception.detection_period)
        return {'map_id': self.cfg.get('bot', {}).get('map_id'),
                'recognizers': self.localization_summary(),
                'allowed': self.allowed, 'keys': sorted(self.driver.active),
                'capture': {'fps': round(self.capture.fps, 1), 'backend': self.capture.backend_name,
                            'error': self.capture.last_error, 'remote': self.windows.status()},
                'esp32': (self.driver.backend.status() if hasattr(self.driver.backend, 'status') else None),
                'vision_fps': round(self.vision.fps, 1),
                'perception': {'fps': round(self.perception.fps, 1),
                               'tracking_fps': round(self.perception.tracking_fps, 1),
                               'effective_target_fps': round(1.0 / eff_det_period, 1) if eff_det_period > 0 else None,
                               'mob_backend': mob_backend(mobs_det),
                               'mob_last_ms': round(getattr(mobs_det, 'last_ms', 0.0), 2),
                               'character_missing_s': round(float(getattr(self_tracker, 'character_missing_s', 0.0)), 2),
                               'error': self.perception.last_error},
                'timings': self.timings.summary(),
                'log_storage': retention_status(),
                'log_writer': writer_status(),
                'process': {'cpu_percent': process.cpu_percent(),
                            **self._diagnostic_memory(process.memory_info()),
                            'threads': process.num_threads(), 'handles': process.num_handles()},
                'combat': self.combat.status(),
                'teleport': dict(getattr(self.motion, 'teleport_stats', {}) or {}),
                'cursor_check': ({'checks': cc.checks, 'found': cc.found, 'corrected': cc.corrected,
                                  'misses': cc.misses, 'max_drift': round(cc.max_drift, 1)}
                                 if cc is not None else None),
                'visual_pose': self.localizer.stats() if self.localizer is not None else None,
                'facing': self._facing_stats(),
                'rope_exit': dict(getattr(self.motion, 'rope_exit_stats', {}) or {}),
                'disk_free_bytes': shutil.disk_usage(self.runtime).free}

    def _facing_stats(self):
        """画面朝向的累计统计（11-28）：票数、改判次数、与按键朝向一致/不一致的帧数、不一致段数。"""
        facing = getattr(getattr(self.perception.engine, 'self_tracker', None), 'facing', None)
        return facing.stats() if facing is not None else None

    def _apply_visual_pose(self, obs):
        """感知线程：人物识别结果交给定位，并同步已确认的画面朝向给驱动层；返回定位此刻发布的位姿。"""
        fdiag = (getattr(obs, 'diag', None) or {}).get('facing') or {}
        if fdiag.get('facing') in ('left', 'right') and isinstance(fdiag.get('confirmed_at'), (int, float)):
            self.driver.visual_facing = fdiag['facing']
            self.driver.visual_facing_at = float(fdiag['confirmed_at'])
        localizer = self.localizer
        if localizer is None:
            return None
        localizer.apply_visual(obs)
        return localizer.latest

    @staticmethod
    def _diagnostic_memory(info):
        """长跑内存分析用：RSS 会被系统修剪工作集，提交量（private）才反映真实占用；
        Python 分配块数单独上涨说明是 Python 对象泄漏，否则多在 OpenCV/torch 原生内存。均为 O(1)。"""
        import gc
        import sys
        memory = {'rss_bytes': info.rss,
                  'private_bytes': getattr(info, 'private', getattr(info, 'vms', None)),
                  'peak_wset_bytes': getattr(info, 'peak_wset', None),
                  'py_blocks': sys.getallocatedblocks(), 'gc_counts': list(gc.get_count())}
        torch = sys.modules.get('torch')   # 只在测谎 YOLO 已加载时读取，不为采样导入 torch
        try:
            if torch is not None and getattr(torch, 'xpu', None) and torch.xpu.is_available():
                memory['xpu_allocated_bytes'] = torch.xpu.memory_allocated()
                memory['xpu_reserved_bytes'] = torch.xpu.memory_reserved()
        except Exception:
            pass
        return memory

    def localization_summary(self) -> str:
        """Report the recognizers actually constructed, not just the configured choice."""
        minimap = type(self.localizer.tracker).__name__ if self.localizer else '地图未加载'
        player = type(self.perception.engine.self_tracker).__name__
        return f"小地图={minimap}，人物={player}，角色模板就绪={self.character_ready}"

    def shutdown(self) -> None:
        self._allow.clear()
        self.executor.cancel.set()
        self.driver.release_all()
        monitor = getattr(self, 'connection_monitor', None)
        if monitor is not None:
            monitor.stop()
        idle_mouse = getattr(self, 'idle_mouse', None)
        if idle_mouse is not None:
            idle_mouse.stop()
        pause_hotkey = getattr(self, 'pause_hotkey', None)
        if pause_hotkey is not None:
            pause_hotkey.stop()
        for operation in (self.hotkey.stop,self.combat.shutdown,self.guard.stop,self.vision.stop,self.perception.stop,
                          self.anticheat.stop,self.capture.stop):
            try:operation()
            except Exception:log.exception('核心关闭模块失败，继续回收其他模块')
        self.driver.release_all()
        mouse_backend = getattr(getattr(self, "mouse", None), "backend", None)
        flush_mouse = getattr(mouse_backend, "flush", None)
        if flush_mouse is not None:
            flush_mouse()
        try:
            self.driver.log_stats()
        except Exception:
            log.exception("按键统计输出失败")
        close_input = getattr(self.driver.backend, "close", None)
        if close_input:
            close_input()
        snapshots = getattr(self, 'stop_snapshots', None)
        if snapshots is not None:
            snapshots.save('core_shutdown', followup=True)
        for saver in (snapshots, getattr(self, 'connection_snapshots', None)):
            if saver is not None and not saver.close():
                log.error('截图后台写入未在时限内完成')
        media = getattr(self, 'detector_media', None)
        if media is not None:
            media.close()
        motion = getattr(self, 'motion_video', None)
        if motion is not None and not motion.close():
            log.error('留证录像未在时限内写完')
        notifier = getattr(self, 'bark_notifier', None)
        if notifier is not None:
            notifier.close()
        diagnostics = getattr(self, 'run_diagnostics', None)
        if diagnostics is not None:
            diagnostics.close()
        perf_guard = getattr(self, '_perf_guard', None)
        if perf_guard is not None:
            perf_guard.release()
        time.sleep(0.05)
