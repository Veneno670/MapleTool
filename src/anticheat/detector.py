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


class EpisodeStats:
    """一次测谎（离开待机到回到待机）里测谎线程的节奏：每帧处理多久、处理到的帧在采集端隔了多久、
    处理时帧已多旧、没有新帧的空转次数。11-25 双机测谎只跟踪了 31.7 帧/秒（单机约 45），用来定位慢在哪。"""

    def __init__(self, started: float):
        self.started = started
        self.process_ms: list[float] = []
        self.capture_gap_ms: list[float] = []   # 相邻两次处理的帧，采集时间相差多少（> 采集周期即隔帧）
        self.loop_gap_ms: list[float] = []      # 相邻两次开始处理相差多少
        self.age_ms: list[float] = []           # 开始处理时这一帧已经采集了多久
        self.stale = 0
        self._last_capture = self._last_start = None

    def frame(self, start: float, end: float, captured: float) -> None:
        self.process_ms.append((end - start) * 1000)
        self.age_ms.append((start - captured) * 1000)
        if self._last_capture is not None:
            self.capture_gap_ms.append((captured - self._last_capture) * 1000)
            self.loop_gap_ms.append((start - self._last_start) * 1000)
        self._last_capture, self._last_start = captured, start

    @staticmethod
    def _q(values, q):
        return round(float(np.percentile(values, q)), 1) if values else None

    def summary(self, ended: float) -> dict:
        q = self._q
        return {"frames": len(self.process_ms), "seconds": round(ended - self.started, 2),
                "fps": round(len(self.process_ms) / max(1e-6, ended - self.started), 1),
                "process_ms": [q(self.process_ms, 50), q(self.process_ms, 90), q(self.process_ms, 100)],
                "capture_gap_ms": [q(self.capture_gap_ms, 50), q(self.capture_gap_ms, 90)],
                "loop_gap_ms": [q(self.loop_gap_ms, 50), q(self.loop_gap_ms, 90)],
                "age_ms": [q(self.age_ms, 50), q(self.age_ms, 90)], "stale_polls": self.stale}


class AntiCheatLoop(threading.Thread):
    """从 CaptureManager 取最新帧喂给 LieDetectorMonitor，不占用小地图定位线程。"""

    def __init__(self, capture, monitor: LieDetectorMonitor, on_tick: Callable[[], None] | None = None,
                 on_frame=None):
        super().__init__(daemon=True, name="AntiCheatLoop")
        self.capture, self.monitor, self.on_tick = capture, monitor, on_tick
        self.on_frame = on_frame
        self._stop = threading.Event()
        self.last_error = ""
        self.last_episode: dict | None = None   # 上一次测谎的节奏统计（EpisodeStats.summary）

    def run(self) -> None:
        last_id = None
        episode: EpisodeStats | None = None
        while not self._stop.is_set():
            t_next = time.perf_counter() + self.monitor.period
            try:
                pkt = self.capture.get_frame()
                if pkt is not None and self.on_frame is not None:
                    self.on_frame(pkt)
                timing = None
                if pkt is not None and (pkt.backend, pkt.frame_id) != last_id:
                    last_id = (pkt.backend, pkt.frame_id)
                    start = time.perf_counter()
                    self.monitor.check_frame(pkt.image, pkt.timestamp)
                    timing = (start, time.perf_counter(), pkt.timestamp)
                active = self.monitor.state != DetectorState.IDLE
                if active:
                    if episode is None:
                        episode = EpisodeStats(timing[0] if timing else time.perf_counter())
                    if timing:
                        episode.frame(*timing)
                    else:
                        episode.stale += 1
                elif episode is not None:
                    self.last_episode = episode.summary(time.perf_counter())
                    episode = None
                    e = self.last_episode
                    log.warning("[M6] 测谎线程节奏：处理 %d 帧 / %.1fs = %.1f 帧/秒；每帧处理 p50/p90/最长 %s ms；"
                                "处理到的帧采集间隔 p50/p90 %s ms；开始处理间隔 p50/p90 %s ms；帧龄 p50/p90 %s ms；"
                                "没有新帧的空转 %d 次", e["frames"], e["seconds"], e["fps"], e["process_ms"],
                                e["capture_gap_ms"], e["loop_gap_ms"], e["age_ms"], e["stale_polls"])
                set_fast = getattr(self.capture, 'set_fast', None)
                if set_fast is not None:
                    set_fast(active)
                if self.on_tick is not None:
                    self.on_tick()
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
                log.exception("测谎检测失败")
            self._stop.wait(max(0.0, t_next - time.perf_counter()))

    def stop(self) -> None:
        self._stop.set()
