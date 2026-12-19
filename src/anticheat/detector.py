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

# 测谎期间的精确节奏（11-26 加，11-29 实测双机 33~36 → 51~53 帧/秒后删掉原节奏和开关）。
# 原来双机只有 33~36 帧/秒，原因有两个——
# 1. 循环用 Event.wait 等下一轮，Windows 默认计时 15.6ms 一格：要等 12ms 实际约 26ms，每秒最多约 30 轮
#    （单机时游戏在同一台电脑上把系统计时精度调到了 1ms，所以约 45）；time.sleep 精确（5ms 实际 5.2ms）。
# 2. 按采集时间戳节流：离上一帧不足一个周期（1/60s）就丢，采集卡时间戳抖几毫秒，16.2ms 的新帧就被丢掉。
PRECISE_POLL_S = 0.001        # 测谎期间没拿到新帧时，隔这么久再取一次
PRECISE_THROTTLE = 0.5        # 测谎期间只丢离上一帧不足半个周期的帧（重复或挤在一起的）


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
                 on_track: Callable[..., None] | None = None):
        """on_track(x, y, uncertainty)：小游戏中每帧的目标客户区坐标，uncertainty 为跟踪器的
        (候选分歧 px, 置信度)，跟踪器不提供时为 None（鼠标跟随据此「拿不准先不跟」，11-29）。"""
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
        # 上一次 check_frame 各段耗时（秒）：状态机识别、事件派发、鼠标跟随（11-26 拆分测谎线程节奏）
        self.last_timing = (0.0, 0.0, 0.0)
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
            limit = self.period
            if self.sm.state != DetectorState.IDLE:
                limit = self.period * PRECISE_THROTTLE
            if now - self._last_check < limit:
                self.last_timing = None      # 被节流：这一帧没处理（AntiCheatLoop 已把它记为看过，不会再处理）
                return []
            self._last_check = now
            self._now = now
            t_update = time.perf_counter()
            result = self.sm.update(frame, timestamp=now)
            update_s = time.perf_counter() - t_update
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
            unc = None
            if target is not None:
                probe = getattr(self.sm.tracker, "uncertainty", None)
                unc = probe() if callable(probe) else None
        t_events = time.perf_counter()
        for event in events:
            log.warning("[M6] 测谎状态 %s → %s：%s", event.old_state.value, event.state.value, event.message)
            if self.on_event is not None:
                try:
                    self.on_event(event)
                except Exception:
                    log.exception("测谎事件回调失败")
        # 事件先派发（ACTIVE 时开启跟随），再送本帧目标
        t_track = time.perf_counter()
        events_s = t_track - t_events
        if target is not None and self.on_track is not None:
            try:
                self.on_track(*target, unc)
            except Exception:
                log.exception("测谎目标回调失败")
        self.last_timing = (update_s, events_s, time.perf_counter() - t_track)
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
        # 11-26 分阶段：每个状态下每轮各段耗时（毫秒）。小游戏中（ACTIVE）是要查的：双机只有 33~36 帧/秒，单机约 45
        self.phases: dict[str, dict[str, list[float]]] = {}
        self._phase_capture: dict[str, float] = {}
        self._phase_first: dict[str, float] = {}
        self._phase_last: dict[str, float] = {}

    def frame(self, start: float, end: float, captured: float) -> None:
        self.process_ms.append((end - start) * 1000)
        self.age_ms.append((start - captured) * 1000)
        if self._last_capture is not None:
            self.capture_gap_ms.append((captured - self._last_capture) * 1000)
            self.loop_gap_ms.append((start - self._last_start) * 1000)
        self._last_capture, self._last_start = captured, start

    PARTS = ("grab", "media", "update", "events", "track", "check_other", "tick", "total", "wait")

    def iteration(self, state: str, start: float, parts: dict[str, float], captured: float | None,
                  throttled: bool = False) -> None:
        """一轮循环：parts 为各段秒数（grab 取帧、media 交给录像、update 识别、events 事件派发、track 鼠标跟随、
        check_other 识别外的其余、tick 弹窗/恢复、total 本轮合计、wait 上一轮结束到这一轮开始）；captured 为
        这一轮处理的新帧的采集时刻（没有新帧时 None，记一次空转）。"""
        ph = self.phases.get(state)
        if ph is None:
            ph = self.phases[state] = {k: [] for k in (*self.PARTS, "capture_gap")}
            ph["stale"] = [0]
            ph["throttled"] = [0]
        self._phase_first.setdefault(state, start)
        self._phase_last[state] = start + parts.get("total", 0.0)
        for k, v in parts.items():
            ph[k].append(v * 1000)
        if throttled:
            ph["throttled"][0] += 1      # 有新帧，但按采集时间算离上一帧不足一个周期，被节流丢掉
            return
        if captured is None:
            ph["stale"][0] += 1
            return
        last = self._phase_capture.get(state)
        if last is not None:
            ph["capture_gap"].append((captured - last) * 1000)
        self._phase_capture[state] = captured

    def phase_summary(self, state: str) -> dict | None:
        ph = self.phases.get(state)
        if not ph or not ph["total"]:
            return None
        q = self._q
        frames = len(ph["update"])
        seconds = max(1e-6, self._phase_last[state] - self._phase_first[state])
        gaps = ph["capture_gap"]
        out = {"frames": frames, "seconds": round(seconds, 2), "fps": round(frames / seconds, 1),
               "stale_polls": ph["stale"][0], "throttled": ph["throttled"][0],
               "skipped_pct": round(100.0 * sum(g > 25.0 for g in gaps) / len(gaps), 1) if gaps else None}
        for k in (*self.PARTS, "capture_gap"):
            out[k] = [q(ph[k], 50), q(ph[k], 90)]
        return out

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
                "age_ms": [q(self.age_ms, 50), q(self.age_ms, 90)], "stale_polls": self.stale,
                "phases": {state: self.phase_summary(state) for state in self.phases}}


class AntiCheatLoop(threading.Thread):
    """从 CaptureManager 取最新帧喂给 LieDetectorMonitor，不占用小地图定位线程。"""

    def __init__(self, capture, monitor: LieDetectorMonitor, on_tick: Callable[[], None] | None = None,
                 on_frame=None):
        super().__init__(daemon=True, name="AntiCheatLoop")
        self.capture, self.monitor, self.on_tick = capture, monitor, on_tick
        self.on_frame = on_frame
        self._halt = threading.Event()
        self.last_error = ""
        self.last_episode: dict | None = None   # 上一次测谎的节奏统计（EpisodeStats.summary）

    def run(self) -> None:
        last_id = None
        episode: EpisodeStats | None = None
        last_end = None
        while not self._halt.is_set():
            t_iter = time.perf_counter()
            t_next = t_iter + self.monitor.period
            active, fresh, failed = False, False, False
            try:
                pkt = self.capture.get_frame()
                t_grab = time.perf_counter()
                if pkt is not None and self.on_frame is not None:
                    self.on_frame(pkt)
                t_media = time.perf_counter()
                timing = None
                if pkt is not None and (pkt.backend, pkt.frame_id) != last_id:
                    last_id = (pkt.backend, pkt.frame_id)
                    start = time.perf_counter()
                    self.monitor.check_frame(pkt.image, pkt.timestamp)
                    timing = (start, time.perf_counter(), pkt.timestamp)
                t_check = time.perf_counter()
                state_now = self.monitor.state          # 只读一次，分段统计也用它
                active = state_now != DetectorState.IDLE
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
                    a = (e.get("phases") or {}).get("ACTIVE")
                    if a:
                        log.warning("[M6] 测谎线程分段（小游戏中）：%d 帧 / %.1fs = %.1f 帧/秒；每轮 p50/p90 ms："
                                    "取帧 %s 录像 %s 识别 %s 事件 %s 鼠标 %s 其余 %s 收尾 %s 合计 %s；轮间等待 %s；"
                                    "采集间隔 %s，隔帧(>25ms) %s%%；空转 %d 次；新帧被节流丢掉 %d 次",
                                    a["frames"], a["seconds"], a["fps"], a["grab"], a["media"], a["update"],
                                    a["events"], a["track"], a["check_other"], a["tick"], a["total"], a["wait"],
                                    a["capture_gap"], a["skipped_pct"], a["stale_polls"], a["throttled"])
                if self.on_tick is not None:
                    self.on_tick()
                t_end = time.perf_counter()
                if active and episode is not None:
                    parts = {"grab": t_grab - t_iter, "media": t_media - t_grab, "tick": t_end - t_check,
                             "total": t_end - t_iter, "wait": 0.0 if last_end is None else t_iter - last_end}
                    last_timing = getattr(self.monitor, "last_timing", (0.0, 0.0, 0.0))
                    throttled = timing is not None and last_timing is None
                    if timing is not None and not throttled:
                        update_s, events_s, track_s = last_timing
                        parts.update(update=update_s, events=events_s, track=track_s,
                                     check_other=max(0.0, (t_check - t_media) - update_s - events_s - track_s))
                    episode.iteration(state_now.value, t_iter, parts,
                                      timing[2] if timing and not throttled else None, throttled)
                fresh = timing is not None
                last_end = t_end
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
                log.exception("测谎检测失败")
                failed = True                # 出错时按原节奏等，免得每 1ms 刷一条错误
            if active and not failed:
                # 测谎期间：处理了新帧就马上取下一帧；没有新帧只等 1ms（time.sleep 精确，Event.wait 有 15.6ms 粒度）
                if not fresh:
                    time.sleep(PRECISE_POLL_S)
            else:
                self._halt.wait(max(0.0, t_next - time.perf_counter()))   # 待机（或出错）按周期等

    def stop(self) -> None:
        self._halt.set()
