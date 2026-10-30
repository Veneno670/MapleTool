"""M6 测谎检测：独立线程读取最新帧，驱动 baseline-v2.6 状态机，检测到即停止战斗。

核心追踪器来自用户手动更新的 ``liedetect_1013_2``；主程序保留自己的 WGC
捕获、战斗暂停/恢复和鼠标接管，仅复用 tracker 的因果识别与状态机。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .tracker.state_machine import DetectorState, LieDetectorStateMachine

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DetectionEvent:
    timestamp: float
    old_state: DetectorState
    state: DetectorState
    message: str
    # ACTIVE→COOLDOWN 且未达到状态机最短会话帧数：几帧的瞬时误触发，不是小游戏结束
    transient: bool = False

    def should_pause_combat(self) -> bool:
        return self.state in (DetectorState.COUNTDOWN, DetectorState.ACTIVE)


class LieDetectorMonitor:
    """状态机的线程安全包装；按状态节流：待机低频，倒计时/小游戏中全速。"""

    def __init__(self, on_event: Callable[[DetectionEvent], None] | None = None,
                 idle_fps: float = 5.0, active_fps: float = 30.0,
                 enable_dialog_sentinel: bool = True,
                 on_track: Callable[[float, float], None] | None = None):
        self.on_event, self.on_track = on_event, on_track
        self.idle_period = 1.0 / idle_fps
        self.active_period = 1.0 / active_fps
        self._lock = threading.Lock()
        self._pending: list[DetectionEvent] = []
        self._last_check = -1e9
        self.sm = LieDetectorStateMachine(
            on_state_change=self._on_state_change,
            enable_dialog_sentinel=enable_dialog_sentinel)
        self.last_result = None
        self.last_event: DetectionEvent | None = None
        self.session_count = 0

    def _on_state_change(self, old: DetectorState, new: DetectorState) -> None:
        # 状态机内部回调：只记录，锁外再派发，避免回调阻塞检测
        self._pending.append(DetectionEvent(self._now, old, new, ""))

    @property
    def period(self) -> float:
        return self.idle_period if self.sm.state == DetectorState.IDLE else self.active_period

    def check_frame(self, frame: np.ndarray, timestamp: float | None = None) -> list[DetectionEvent]:
        """处理一帧；未到节流时间返回空列表。返回本帧产生的状态转换事件。"""
        now = time.perf_counter() if timestamp is None else float(timestamp)
        with self._lock:
            if now - self._last_check < self.period:
                return []
            self._last_check = now
            self._now = now
            result = self.sm.update(frame, timestamp=now)
            self.last_result = result
            self.session_count = self.sm.session_count
            events = [DetectionEvent(e.timestamp, e.old_state, e.state, result.message,
                                     transient=(e.old_state == DetectorState.ACTIVE
                                                and e.state == DetectorState.COOLDOWN
                                                and not result.just_exited_active))
                      for e in self._pending]
            self._pending.clear()
            if events:
                self.last_event = events[-1]
            tr = result.track_result
            target = ((tr.x, tr.y) if result.state == DetectorState.ACTIVE and tr is not None
                      and tr.initialized else None)
        for event in events:
            log.warning("[M6] 测谎状态 %s → %s：%s", event.old_state.value, event.state.value, event.message)
            if self.on_event is not None:
                try:
                    self.on_event(event)
                except Exception:
                    log.exception("测谎事件回调失败")
        # 事件先派发（ACTIVE 时开启跟随），再送本帧目标
        if target is not None and self.on_track is not None:
            try:
                self.on_track(*target)
            except Exception:
                log.exception("测谎目标回调失败")
        return events

    @property
    def state(self) -> DetectorState:
        return self.sm.state

    def is_active(self) -> bool:
        return self.sm.state in (DetectorState.COUNTDOWN, DetectorState.ACTIVE)

    def status(self) -> dict:
        with self._lock:
            r, e = self.last_result, self.last_event
            tr = r.track_result if r is not None else None
            return {
                "state": self.sm.state.value,
                "active": self.is_active(),
                "sessions": self.session_count,
                "message": r.message if r is not None else "",
                "dialog_bbox": r.dialog_bbox if r is not None else None,
                "arena_roi": tr.dialog_roi if tr is not None else None,
                "target": ([round(tr.x, 1), round(tr.y, 1)] if tr is not None and tr.initialized else None),
                "last_event": None if e is None else {
                    "from": e.old_state.value, "to": e.state.value, "t": round(e.timestamp, 3)},
            }

    def reset(self) -> None:
        with self._lock:
            self.sm.reset()
            self._pending.clear()


class AntiCheatLoop(threading.Thread):
    """从 CaptureManager 取最新帧喂给 LieDetectorMonitor，不占用小地图定位线程。"""

    def __init__(self, capture, monitor: LieDetectorMonitor, on_tick: Callable[[], None] | None = None,
                 on_frame=None):
        super().__init__(daemon=True, name="AntiCheatLoop")
        self.capture, self.monitor, self.on_tick = capture, monitor, on_tick
        self.on_frame = on_frame
        self._stop = threading.Event()
        self.last_error = ""

    def run(self) -> None:
        last_id = None
        while not self._stop.is_set():
            t_next = time.perf_counter() + self.monitor.period
            try:
                pkt = self.capture.get_frame()
                if pkt is not None and self.on_frame is not None:
                    self.on_frame(pkt)
                if pkt is not None and (pkt.backend, pkt.frame_id) != last_id:
                    last_id = (pkt.backend, pkt.frame_id)
                    self.monitor.check_frame(pkt.image, pkt.timestamp)
                set_fast = getattr(self.capture, 'set_fast', None)
                if set_fast is not None:
                    set_fast(self.monitor.state != DetectorState.IDLE)
                if self.on_tick is not None:
                    self.on_tick()
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
                log.exception("测谎检测失败")
            self._stop.wait(max(0.0, t_next - time.perf_counter()))

    def stop(self) -> None:
        self._stop.set()
