"""11-26：测谎线程分阶段节奏统计（双机小游戏中只有 33~36 帧/秒，单机约 45，查慢在哪）。"""
import random
import threading
import time
from types import SimpleNamespace

import numpy as np

from src.anticheat.detector import AntiCheatLoop, EpisodeStats, LieDetectorMonitor
from src.anticheat.tracker.state_machine import DetectorState


def test_phase_summary_splits_parts_and_counts_skips():
    e = EpisodeStats(0.0)
    t = 0.0
    for i in range(20):
        e.iteration("ACTIVE", t, {"grab": .001, "media": 0, "update": .015, "events": 0, "track": .001,
                                  "check_other": 0, "tick": .001, "total": .018, "wait": 0},
                    t, throttled=False)
        t += 1 / 60 if i % 2 else 2 / 60
    e.iteration("ACTIVE", t, {"grab": .001, "media": 0, "tick": 0, "total": .001, "wait": .015}, None, throttled=True)
    e.iteration("COUNTDOWN", 0.0, {"grab": .001, "media": 0, "tick": 0, "total": .001, "wait": 0}, None)
    a = e.phase_summary("ACTIVE")
    assert a["frames"] == 20 and a["throttled"] == 1 and a["stale_polls"] == 0
    assert a["update"][0] == 15.0 and a["skipped_pct"] == 52.6       # 19 个间隔里 10 个是 33ms
    assert e.summary(1.0)["phases"]["COUNTDOWN"]["stale_polls"] == 1


def test_monitor_marks_throttled_frames():
    m = LieDetectorMonitor(active_fps=60)
    m.sm.state = DetectorState.ACTIVE
    m.sm.update = lambda frame, timestamp=None: SimpleNamespace(state=DetectorState.ACTIVE, track_result=None)
    m.check_frame(None, 1.0)
    assert m.last_timing is not None
    m.check_frame(None, 1.0 + 0.006)             # 只隔 6ms（不足半个周期）：被节流
    assert m.last_timing is None
    m.check_frame(None, 1.0 + 0.0162)
    assert m.last_timing is not None


def test_loop_logs_active_breakdown_with_jittered_card_frames(caplog):
    """60 帧/秒、采集时间抖 ±0.6ms 的画面：小游戏结束后打出分段日志，抖动的新帧不被节流。"""
    t0 = time.perf_counter()

    class Capture:
        """采集卡按自己的 60 帧/秒出帧，到达 PC1 的时刻各自抖 ±0.6ms。"""
        def get_frame(self):
            k = int((time.perf_counter() - t0) * 60)
            jitter = random.Random(k).uniform(-0.0006, 0.0006)
            return SimpleNamespace(backend="card", frame_id=k, timestamp=t0 + k / 60 + jitter, image=None)

    m = LieDetectorMonitor(active_fps=60)
    phase = {"s": DetectorState.ACTIVE}

    def update(frame, timestamp=None):
        m.sm.state = phase["s"]
        return SimpleNamespace(state=phase["s"], track_result=None)
    m.sm.update = update
    m.sm.state = DetectorState.ACTIVE
    loop = AntiCheatLoop(Capture(), m)
    loop.start()
    time.sleep(1.0)
    phase["s"] = DetectorState.IDLE
    m.sm.state = DetectorState.IDLE
    deadline = time.perf_counter() + 2
    while loop.last_episode is None and time.perf_counter() < deadline:
        time.sleep(0.02)
    loop.stop()
    a = loop.last_episode["phases"]["ACTIVE"]
    assert a["frames"] > 10 and a["throttled"] == 0
    assert any("测谎线程分段（小游戏中）" in r.getMessage() for r in caplog.records)


def test_throttle_only_drops_frames_closer_than_half_a_period():
    m = LieDetectorMonitor(active_fps=60)
    m.sm.state = DetectorState.ACTIVE
    m.sm.update = lambda frame, timestamp=None: SimpleNamespace(state=DetectorState.ACTIVE, track_result=None)
    m.check_frame(None, 1.0)
    m.check_frame(None, 1.0162)                      # 采集卡抖动：只隔 16.2ms，照样处理
    assert m.last_timing is not None
    m.check_frame(None, 1.0162 + 0.006)              # 只隔 6ms：丢
    assert m.last_timing is None
    idle = LieDetectorMonitor(idle_fps=5)
    idle.sm.update = lambda frame, timestamp=None: SimpleNamespace(state=DetectorState.IDLE, track_result=None)
    idle.check_frame(None, 1.0)
    idle.check_frame(None, 1.15)                     # 待机不变：仍按 200ms 节流
    assert idle.last_timing is None


def _sim_fps(seconds=1.5):
    t0 = time.perf_counter()

    class Capture:
        def get_frame(self):
            k = int((time.perf_counter() - t0) * 60)
            jitter = random.Random(k).uniform(-0.002, 0.002)
            return SimpleNamespace(backend="card", frame_id=k, timestamp=t0 + k / 60 + jitter, image=None)

    m = LieDetectorMonitor(active_fps=60)
    phase = {"s": DetectorState.ACTIVE}

    def update(frame, timestamp=None):
        m.sm.state = phase["s"]
        return SimpleNamespace(state=phase["s"], track_result=None)
    m.sm.update = update
    m.sm.state = DetectorState.ACTIVE
    loop = AntiCheatLoop(Capture(), m)
    loop.start()
    time.sleep(seconds)
    phase["s"] = m.sm.state = DetectorState.IDLE
    deadline = time.perf_counter() + 2
    while loop.last_episode is None and time.perf_counter() < deadline:
        time.sleep(0.02)
    loop.stop()
    return loop.last_episode["phases"]["ACTIVE"]


def test_pacing_processes_nearly_every_card_frame():
    """11-26：60 帧/秒、时间戳抖 ±2ms 的采集卡，测谎期间几乎每帧都处理（原节奏只有 33~36，11-29 实机 51~53）。"""
    a = _sim_fps()
    assert a["fps"] >= 50 and a["throttled"] == 0
