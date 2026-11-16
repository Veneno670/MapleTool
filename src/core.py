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
from src.common.images import save_png
from src.capture.capture import CaptureManager
from src.common.config import ROOT, runtime_dir
from src.common.storage import StorageManager
from src.input.input_driver import FocusGuard, InputDriver, SendInputBackend
from src.motion.controller import MotionController, MotionParams
from src.motion.navigator import Navigator
from src.motion.route_risk import RouteRisk, RouteRiskParams
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.window import win32
from src.window.window_manager import WindowManager
from src.world.localizer import Localizer
from src.perception.observation import ObservationStore
from src.perception.engine import PerceptionEngine, PerceptionLoop
from src.perception.mob_yolo import build_mob_detector, mob_backend
from src.combat.loop import CombatLoop
from src.anticheat.detector import AntiCheatLoop, DetectionEvent, LieDetectorMonitor
from src.anticheat.mouse import MouseFollower

log = logging.getLogger(__name__)

EventSink = Callable[[dict], None]


def make_input_backend(cfg: dict):
    name = str(cfg.get("backend", "sendinput"))
    if name == "sendinput":
        gap = float(cfg.get("sendinput_gap_ms", 0) or 0)
        if gap:
            log.warning("卡方向键验证实验：SendInput 相邻按键间隔 %.1fms（模拟硬件输入节奏）", gap)
        repeat = None
        if cfg.get("sendinput_repeat", False):
            from src.input.key_audit import repeat_timing
            repeat = repeat_timing()
            log.warning("卡方向键验证实验：SendInput 模拟硬件键盘自动重复（延迟 %.0fms、每 %.1fms 一次，取自 Windows 键盘设置）",
                        repeat[0] * 1000, repeat[1] * 1000)
        return SendInputBackend(gap, repeat=repeat)
    if name == "esp32":
        from src.input.esp32_hid import Esp32Hid
        return Esp32Hid.from_cfg(cfg.get("esp32", {}))
    raise ValueError(f"未知的输入方式: {name}")


class ConsoleCore:
    def __init__(self, cfg: dict, input_backend=None):
        self.cfg = cfg
        from src.common.timings import Timings
        self.timings = Timings()
        self.runtime = runtime_dir(cfg)
        self.storage = StorageManager(
            self.runtime, int(float(cfg["runtime"]["storage_limit_gb"]) * 2**30)
        )
        self.windows = WindowManager(cfg)
        self.capture = CaptureManager(cfg, self.windows)
        from src.common.stop_snapshot import StopSnapshot
        self.stop_snapshots = StopSnapshot(self.runtime/'shots'/'stops', self.capture)
        from src.common.bark import BarkNotifier
        self.bark_notifier = BarkNotifier(ROOT/'config/bark.local.json')
        self._allow = threading.Event()   # 「允许控制」：每次启动默认关闭
        self.driver = InputDriver(cfg["input"]["keys"], input_backend or make_input_backend(cfg["input"]),
                                  gate=self._gate, exclusive=cfg["input"].get("exclusive_keys", True),
                                  overlap_s=float(cfg["combat"].get("walk_cast_release_ms", 0)) / 1000)
        self.driver.action_gap_s = float(cfg["combat"].get("cast_after_move_ms", 30)) / 1000
        self.driver.min_direction_hold_s = float(cfg["input"].get("min_direction_hold_ms", 30)) / 1000
        if hasattr(self.driver.backend, "on_failure"):
            self.driver.backend.on_failure = self._on_input_failure
        self.key_audit = None
        backend = self.driver.backend
        # ESP32，或 SendInput 间隔实验期间，才核对按键并导出事件
        if ((hasattr(backend, "on_pong") or getattr(backend, "gap_s", 0) or getattr(backend, "repeat", None))
                and cfg["input"].get("key_audit", True)):
            from src.input.key_audit import KeyAudit, RawKeyboardMonitor
            self.key_audit = KeyAudit(self.driver.backend, RawKeyboardMonitor.start_or_none(),
                                      dump_dir=self.runtime / "key_events")
            self.driver.add_listener(self.key_audit.on_driver_key)
            if hasattr(backend, "on_pong") and self.key_audit.raw is not None:
                # 硬件键盘才有 Windows 自动重复：松方向键避开刚重复过的窗口（11-09 卡键规律）
                self.driver.repeat_monitor = self.key_audit.raw
                self.driver.repeat_guard_s = float(cfg["input"].get("repeat_guard_ms", 7)) / 1000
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
        from src.common.hp_bar_evidence import from_config as hp_bar_evidence
        engine.hp_evidence = self.hp_bar_evidence = hp_bar_evidence(self.runtime, cfg)
        from src.common.spawn_capture import from_config as spawn_capture, spawn_points
        engine.spawn_capture = self.spawn_capture = spawn_capture(self.runtime, cfg, lambda: spawn_points(self.map_doc))
        fade_cfg = cfg.get("perception", {}).get("spawn_fade", {})
        if fade_cfg.get("enabled", False):
            from src.perception.spawn_fade import SpawnFadeDetector
            engine.spawn_fade = SpawnFadeDetector(ROOT / "data/templates/mobs", lambda: spawn_points(self.map_doc), fade_cfg)
        self.perception = PerceptionLoop(self.observations, engine,
                                        cfg.get("perception", {}).get("fps", 12),
                                        cfg.get("perception", {}).get("tracking_fps", 24))
        self.combat = CombatLoop(self, self.map_doc)
        self.perception.add_listener(self.combat.wake)

        ac = cfg.get("anticheat", {})
        from src.anticheat.media import DetectorMedia
        self.detector_media = DetectorMedia(None, self.runtime/'recordings'/'lie-detector', ac, self.emit)
        self._resume_lock = threading.RLock()
        self._resume_at = self._resume_deadline = self._resume_strategy = None
        self._resume_route = None         # 被打断会话的指定平台路线；None 即全图巡逻
        self._resume_pending = False      # 被测谎打断、等待恢复的会话
        self._resume_cancel_event = None
        self._paused_by_detector = False  # 无预告的测谎信号已暂停会话，等状态机确认真伪
        self.mouse = MouseFollower(lambda: self.windows.find() or 0,
                                   lambda: self.allowed and self._game_foreground(),
                                   str(ac.get("interrupt_key", "F7")),
                                   self.driver.backend.mouse_backend()
                                   if hasattr(self.driver.backend, "mouse_backend") else None,
                                   self.runtime / "recordings" / "lie-mouse")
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
                                                 self.mouse.click, ac)
            except ValueError as exc:
                log.error("测谎通过弹窗自动确认不可用：%s", exc)
        self.anticheat = AntiCheatLoop(self.capture, self.lie_detector, on_tick=self._anticheat_tick,
                                      on_frame=self.detector_media.offer_frame)
        from src.common.connection_monitor import ConnectionMonitor
        self.connection_snapshots = StopSnapshot(self.runtime/'shots'/'connection', self.capture)
        from src.common.minimap_evidence import from_config as minimap_evidence
        self.minimap_evidence = minimap_evidence(self.runtime, cfg)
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
                narrow_jump_runup=cfg.get('combat', {}).get('narrow_jump_runup', True),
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
        hwnd = self.windows.find()
        return bool(hwnd) and win32.foreground_window() == hwnd

    def focus_game_window(self):
        """仅请求激活游戏窗口；调用方仍须确认输入门控才可恢复。"""
        if not self.allowed or self.executor.cancel.is_set():
            return
        hwnd = self.windows.find()
        if hwnd:
            win32.activate_window(hwnd)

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
            self._allow.set()
        else:
            self._allow.clear()
            self.emergency_stop("关闭允许控制")
        self.emit({"type": "allow", "value": value})

    def _on_input_failure(self, reason: str) -> None:
        self._allow.clear()
        self.emergency_stop(f"硬件输入失效：{reason}")
        self.emit({"type": "allow", "value": False, "reason": reason})

    def _on_lie_detector_event(self, event: DetectionEvent) -> None:
        """M6：测谎预告或小游戏出现即松开全部按键并暂停巡逻（会话与路线进度保留）；
        小游戏结束后点击「成功通过」弹窗的确认，再从暂停处继续同一会话。
        anticheat.pause_session=false 时沿用旧逻辑：停止会话，回到待机后按原路线重启。"""
        ac = self.cfg.get("anticheat", {})
        self.emit({"type": "lie_detector", "from": event.old_state.value,
                   "state": event.state.value, "message": event.message,
                   "monotonic":event.timestamp,"transient":event.transient})
        media = getattr(self, 'detector_media', None)
        if media is not None:
            try:
                media.on_state(event.state.value, event.timestamp)
            except Exception:
                log.exception('测谎录像/提示音启动失败')
        # 预告→小游戏→通过弹窗期间战斗暂停，倒计时起人物无敌、按键已松开，位置不会变：
        # 暂停怪物检测、人物识别与小地图定位降频，省下的 CPU 给 YOLO；回到待机即恢复（离继续战斗还有 resume_delay_s）
        testing = event.state.value != "IDLE"
        perception = getattr(self, 'perception', None)
        if perception is not None:
            perception.set_lie_detector(testing, pause_mobs=ac.get("pause_mob_detection", True),
                                        tracking_fps=float(ac.get("tracking_fps_during_test", 0)))
        vision = getattr(self, 'vision', None)
        if vision is not None:
            vision.set_lie_detector(testing, float(ac.get("localization_fps_during_test", 0)))
        if event.state.value == "ACTIVE":
            self.mouse.begin()
        elif event.old_state.value == "ACTIVE":
            self.mouse.end()
        if event.should_pause_combat():
            # 测谎开始：无论是否在巡逻都先松开全部按键
            self.driver.release_all()
        confirm = getattr(self, "confirm", None)
        if (confirm is not None and event.old_state.value == "ACTIVE"
                and event.state.value == "COOLDOWN" and not event.transient):
            # 弹窗比状态机判定结束早约 0.1s 出现；从此刻开始观察并点击确认
            confirm.start(time.perf_counter())
        with self._resume_lock:
            if ac.get("pause_session", True):
                self._pause_for_lie_detector(event, ac)
                return
            if (event.state.value == "ACTIVE" and event.old_state.value == "IDLE"
                    and ac.get("pause_until_confirmed", True) and ac.get("stop_combat", True)
                    and self.combat.running):
                # 无预告直接出现：先暂停（松键、不派发），状态机确认不是几帧误触发后再停止会话。
                self._resume_at = None
                self._paused_by_detector = self.combat.pause("lie_detector_pause")
            elif event.should_pause_combat():
                self._resume_at = None
                if ac.get("stop_combat", True) and self.combat.running:
                    self._stop_for_lie_detector(f"lie_detector_{event.state.value.lower()}")
            elif event.old_state.value == "ACTIVE" and self._paused_by_detector:
                self._paused_by_detector = False
                if event.transient and self.combat.running:
                    # 瞬时误触发：原会话、路线进度和统计原样继续
                    self.combat.resume()
                    self.emit({"type": "lie_detector_resume", "ok": True, "transient": True})
                elif self.combat.running:
                    # 真实小游戏结束：按原逻辑停止，回到待机后按原路线重启
                    self._stop_for_lie_detector("lie_detector_active")
            elif (event.state.value == "IDLE" and self._resume_pending
                  and ac.get("auto_resume", True)):
                now = time.perf_counter()
                self._resume_at = now + float(ac.get("resume_delay_s", 2.0))
                self._resume_deadline = self._resume_at + float(ac.get("resume_timeout_s", 30.0))

    def _pause_for_lie_detector(self, event: DetectionEvent, ac: dict) -> None:
        """暂停模式：预告/小游戏期间会话暂停，结束并确认弹窗后继续原会话，不重新规划路线。"""
        state, old = event.state.value, event.old_state.value
        if event.should_pause_combat():
            self._resume_at = None
            if ac.get("stop_combat", True) and self.combat.running and not self._paused_by_detector:
                self._paused_by_detector = self.combat.pause("lie_detector_pause")
            return
        if not self._paused_by_detector:
            return
        if old == "ACTIVE" and event.transient:
            # 瞬时误触发：原会话、路线进度和统计原样继续
            self._paused_by_detector = False
            if self.combat.resume():
                self.emit({"type": "lie_detector_resume", "ok": True, "transient": True})
            return
        if state == "IDLE":
            if not ac.get("auto_resume", True):
                self._paused_by_detector = False
                self.combat.stop_session("lie_detector_active")
                return
            self._resume_at = time.perf_counter() + float(ac.get("resume_delay_s", 2.0))
            self._resume_deadline = self._resume_at + float(ac.get("resume_timeout_s", 30.0))

    def _stop_for_lie_detector(self, reason: str) -> None:
        # 记住被测谎打断的会话；用户手动停止/启动会清除
        self._resume_pending, self._resume_strategy = True, self.combat.strategy
        self._resume_cancel_event=threading.Event()
        self._resume_route = getattr(self.combat, 'route_source', None)
        self.combat.stop_session(reason)

    def _anticheat_tick(self) -> None:
        """AntiCheatLoop 每轮调用：先处理测谎通过弹窗，再到时恢复；未就绪则每秒重试直到超时。"""
        if not ConsoleCore._confirm_tick(self):
            return   # 弹窗还在：确认完成前不恢复，否则角色动不了、弹窗也挡住人物识别
        with self._resume_lock:
            if self._resume_at is None or self.lie_detector.is_active():
                return
            now = time.perf_counter()
            if now < self._resume_at:
                return
            if self._paused_by_detector and not self._resume_pending:
                # 暂停模式：继续同一会话
                self._paused_by_detector = False
                self._resume_at = None
                ok = self.combat.resume()
                route = getattr(self.combat, "route_source", None)
                log.warning("[M6] 测谎结束，%s", "继续原巡逻会话" if ok else "原会话已结束，不再恢复")
                self.emit({"type": "lie_detector_resume", "ok": ok, "strategy": self.combat.strategy,
                           "route": route if isinstance(route, str) else None,
                           **({} if ok else {"error": "会话已停止"})})
                return
            strategy, route = self._resume_strategy, self._resume_route
            token=getattr(self,'_resume_cancel_event',None)
            if token is None:self._resume_cancel_event=token=threading.Event()
        # Route preparation must not hold the resume lock: status/cancel remain fast.
        error=None
        try:
            method=getattr(self.combat,'start_resume_session',None)
            result=(method(strategy=strategy,route=route,cancel_event=token) if callable(method)
                    else self.combat.start_session(approved=True,strategy=strategy,route=route))
            if isinstance(result,dict) and result.get('running') is not True:
                raise RuntimeError(str(result.get('stop_reason') or '自动恢复未成功'))
        except Exception as exc:error=exc
        with self._resume_lock:
            if token.is_set() or self._resume_cancel_event is not token:return
            if error is not None:
                if now >= self._resume_deadline:
                    self._cancel_lie_detector_resume()
                    log.warning("[M6] 测谎结束后自动恢复失败，放弃：%s", error)
                    self.emit({"type": "lie_detector_resume", "ok": False, "error": str(error)})
                else:
                    self._resume_at = now + 1.0
                return
            self._cancel_lie_detector_resume()
        log.warning("[M6] 测谎结束，已按 strategy=%s route=%s 恢复巡逻战斗", strategy, route)
        self.emit({"type": "lie_detector_resume", "ok": True, "strategy": strategy,
                   "route": route if isinstance(route, str) else None})

    def _confirm_tick(self) -> bool:
        """测谎通过弹窗：观察中点击确认（最多 confirm_clicks 次）。返回是否已无待处理弹窗。"""
        confirm = getattr(self, "confirm", None)
        if confirm is None or not confirm.watching:
            return True
        packet = self.capture.get_frame()
        result = confirm.tick(packet.image if packet is not None else None, time.perf_counter())
        if result is None:
            return False
        if result != "timeout":
            log.warning("[M6] 测谎通过弹窗：%s（点击 %d 次）", result, confirm.clicks)
        self.emit({"type": "lie_detector_confirm", "result": result, "clicks": confirm.clicks})
        delay = float(self.cfg.get("anticheat", {}).get("confirm_resume_delay_s", 0.5))
        with self._resume_lock:
            if self._resume_at is not None:
                # 弹窗关闭后稍等界面恢复再继续
                self._resume_at = max(self._resume_at, time.perf_counter() + delay)
        return True

    def _cancel_lie_detector_resume(self) -> None:
        with self._resume_lock:
            token=getattr(self,'_resume_cancel_event',None)
            if token is not None:token.set()
            self._resume_cancel_event=None
            self._resume_at = self._resume_strategy = self._resume_route = None
            self._resume_pending = self._paused_by_detector = False

    def cancel_auto_resume(self) -> dict:
        with self._resume_lock:
            paused = self._paused_by_detector and not self._resume_pending
            pending = self._resume_pending or paused
            token=getattr(self,'_resume_cancel_event',None)
            self._cancel_lie_detector_resume()
        if paused and self.combat.running:
            # 暂停模式下取消恢复 = 结束被测谎暂停的会话，否则会一直停在暂停状态
            self.combat.stop_session('auto_resume_cancelled')
        if pending and callable(getattr(self.combat,'cancel_resume_start',None)):
            self.combat.cancel_resume_start(token)
        if pending:self.emit({'type':'lie_detector_resume','ok':False,'cancelled':True})
        return {'cancelled': True, 'pending_was': pending}

    def resume_status(self) -> dict:
        with self._resume_lock:
            return {'pending': self._resume_pending or self._paused_by_detector,
                    'in_s': max(0., self._resume_at-time.perf_counter()) if self._resume_at is not None else None,
                    'strategy': self._resume_strategy,
                    'route': self._resume_route if isinstance(self._resume_route, str) else None}

    def emergency_stop(self, reason: str = "急停") -> None:
        # Close the input gate and release keys before waiting for session locks.
        self.executor.cancel.set()
        self.driver.release_all()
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
        self.emergency_stop(reason)
        self._allow.clear()
        self.emit({"type": "allow", "value": False, "reason": reason})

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
                'spawn_capture': getattr(self, 'spawn_capture', None) is not None,
                'hp_bar_evidence': getattr(self, 'hp_bar_evidence', None) is not None,
                'minimap_evidence': getattr(self, 'minimap_evidence', None) is not None,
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
            "admin": win32.is_admin(),
            "allowed": self.allowed,
            "performance": self.performance_state(),
            "window": None if info is None else {
                "hwnd": info.hwnd, "title": info.title, "class": info.class_name,
                "client": info.client, "frame": info.frame, "window": info.window,
                "dpi": info.dpi, "minimized": info.minimized, "foreground": info.foreground,
                "client_size_ok": self.windows.size_ok(info),
            },
            "capture": {"backend": self.capture.backend_name, "fps": round(self.capture.fps, 1),
                        "last_error": self.capture.last_error},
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
        return self.combat.start_session(approved, strategy=strategy, route=route)

    def start_combat_request(self, request_id: int, *, strategy=None, route=None) -> dict:
        # Reservation and commit share the loop's lock/generation with stop_session.
        # Do not hold the resume lock while preparing a route.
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
            self.driver.release_all()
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
        self.windows.find()
        log.info("core started, admin=%s", win32.is_admin())
        log.info("[识别器] %s", self.localization_summary())

    def _lie_detector_busy(self):
        """测谎预告、小游戏、确认弹窗期间为真：留证录像在此期间不写盘。"""
        return self.lie_detector.state.value != 'IDLE'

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
        return {'map_id': self.cfg.get('bot', {}).get('map_id'),
                'recognizers': self.localization_summary(),
                'allowed': self.allowed, 'keys': sorted(self.driver.active),
                'capture': {'fps': self.capture.fps, 'backend': self.capture.backend_name,
                            'error': self.capture.last_error},
                'vision_fps': self.vision.fps,
                'perception': {'fps': self.perception.fps, 'tracking_fps': self.perception.tracking_fps,
                               'error': self.perception.last_error},
                'timings': self.timings.summary(),
                'log_storage': retention_status(),
                'log_writer': writer_status(),
                'process': {'cpu_percent': process.cpu_percent(),
                            **self._diagnostic_memory(process.memory_info()),
                            'threads': process.num_threads(), 'handles': process.num_handles()},
                'combat': self.combat.status(),
                'disk_free_bytes': shutil.disk_usage(self.runtime).free}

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
        for operation in (self.hotkey.stop,self.combat.shutdown,self.guard.stop,self.vision.stop,self.perception.stop,
                          self.anticheat.stop,self.capture.stop):
            try:operation()
            except Exception:log.exception('核心关闭模块失败，继续回收其他模块')
        self.driver.release_all()
        try:
            self.driver.log_overlaps()
        except Exception:
            log.exception("按键重叠统计输出失败")
        close_input = getattr(self.driver.backend, "close", None)
        if close_input:
            close_input()
        if getattr(self, "key_audit", None) is not None:
            self.key_audit.close()
        snapshots = getattr(self, 'stop_snapshots', None)
        if snapshots is not None:
            snapshots.save('core_shutdown', followup=True)
        for saver in (snapshots, getattr(self, 'connection_snapshots', None),
                      getattr(self, 'minimap_evidence', None), getattr(self, 'hp_bar_evidence', None),
                      getattr(self, 'spawn_capture', None)):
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
        time.sleep(0.05)


class VisionLoop(threading.Thread):
    """视觉主线程（D10：30 FPS）：取最新帧 → 小地图定位。结果放在 localizer.latest 供各处读取。"""

    def __init__(self, core: ConsoleCore, fps: float):
        super().__init__(daemon=True, name="VisionLoop")
        self.core = core
        self.period = 1.0 / fps
        self._slow_period = None          # 测谎期间降频后的周期；None = 正常频率
        self._halt = threading.Event()
        self._wake = threading.Event()    # 退出测谎或停止时立即叫醒
        self.fps = 0.0
        self.identify_period = float(core.cfg.get("minimap", {}).get("identify_period_s", 1.0))

    @property
    def throttled(self) -> bool:
        return self._slow_period is not None

    def set_lie_detector(self, active: bool, fps: float = 0.) -> None:
        """测谎期间人物无敌、按键已松开，位置不变：小地图定位降到 fps 次/秒（0 = 不降）。
        要比人物识别的降频高，免得感知拿到超过 0.25s 的定位而清空人物跟踪。退出后立即叫醒。"""
        slow = 1.0 / float(fps) if active and fps and float(fps) > 0 else None
        if slow is not None:
            slow = max(slow, self.period)
        if slow != self._slow_period:
            self._slow_period = slow
            log.info('小地图定位%s', f'降到 {1 / slow:g} 次/秒（测谎）' if slow else '恢复原频率')
        if not active:
            self._wake.set()

    def run(self) -> None:
        last_id, count, t0 = None, 0, time.perf_counter()
        identify_at = 0.0
        while not self._halt.is_set():
            self._wake.clear()     # 先清再处理：处理期间来的叫醒不会丢
            t_next = time.perf_counter() + (self._slow_period or self.period)
            loc = self.core.localizer
            pkt = self.core.capture.get_frame()
            if pkt is not None and (pkt.backend, pkt.frame_id) != last_id:
                last_id = (pkt.backend, pkt.frame_id)
                pose = None
                if loc is not None:
                    try:
                        locate_started=time.perf_counter()
                        pose = loc.update(pkt.image, pkt.timestamp)
                        localization_ms = (time.perf_counter()-locate_started)*1000
                        self.core.timings.add('localization', localization_ms)
                        combat = self.core.combat
                        context = combat.tracking_context()
                        evidence = getattr(self.core, 'minimap_evidence', None)
                        if evidence is not None:
                            evidence.observe(pkt.image, pose, pkt.timestamp, mode=context.mode,
                                             extra={'frame_id': pkt.frame_id,
                                                    'map_id': self.core.cfg.get('bot', {}).get('map_id'),
                                                    'keys': sorted(self.core.driver.active)})
                        diagnostics = getattr(self.core, 'run_diagnostics', None)
                        if diagnostics is not None and diagnostics.due(
                                'localization', (pose.ok, pose.reason, pose.platform_id, pose.rope_id)):
                            diagnostics.offer('localization', {
                                'frame_id': pkt.frame_id, 'timestamp': pkt.timestamp,
                                'capture_backend': pkt.backend, 'shape': list(pkt.image.shape),
                                'map_id': self.core.cfg.get('bot', {}).get('map_id'),
                                'processing_ms': localization_ms,
                                'age_s': max(0., time.perf_counter()-pkt.timestamp),
                                'pose': pose.brief(), 'keys': sorted(self.core.driver.active),
                                'context': context.brief()})
                        self.core.observations.publish(
                            pkt, pose, self.core.driver.active, self.core.driver.facing, context)
                    except Exception:
                        log.exception("localization failed")
                # 小地图与当前地图对不上（换图/配置地图不符）时，约每秒识别一次实际所在地图
                now = time.perf_counter()
                if (pose is None or not pose.ok) and now >= identify_at:
                    identify_at = now + self.identify_period
                    try:
                        self.core._maybe_switch_map(pkt.image)
                    except Exception:
                        log.exception("map identification failed")
                count += 1
            now = time.perf_counter()
            if now - t0 >= 1.0:
                self.fps, count, t0 = count / (now - t0), 0, now
            self._wake.wait(max(0.0, t_next - time.perf_counter()))

    def stop(self) -> None:
        self._halt.set()
        self._wake.set()
        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout=2.)
