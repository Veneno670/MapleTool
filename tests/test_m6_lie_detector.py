"""M6 测谎检测：真实 F162 帧（1366×690 场景裁剪）回放、节流、事件与战斗停止接线。"""
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.anticheat.detector import DetectionEvent, LieDetectorMonitor
from src.anticheat.tracker.state_machine import DetectorState

FIX = Path(__file__).parent / "fixtures" / "m6"


def _frame(name):
    img = cv2.imread(str(FIX / name))
    if img is None:
        pytest.skip(f"缺少fixture {name}")
    return img


def _feed(monitor, img, t0, seconds, fps=30):
    events = []
    for k in range(int(seconds * fps)):
        events += monitor.check_frame(img, t0 + k / fps)
    return events


def test_blank_frames_stay_idle():
    m = LieDetectorMonitor()
    blank = np.zeros((768, 1366, 3), np.uint8)
    assert _feed(m, blank, 0.0, 2.0) == []
    assert m.state == DetectorState.IDLE and not m.is_active()


def test_idle_throttles_to_idle_fps():
    m = LieDetectorMonitor(idle_fps=5)
    blank = np.zeros((768, 1366, 3), np.uint8)
    _feed(m, blank, 0.0, 2.0, fps=30)
    assert m.sm.total_frames == 10


def test_real_normal_frame_no_false_positive():
    m = LieDetectorMonitor()
    assert _feed(m, _frame("normal.jpg"), 0.0, 3.0) == []
    assert m.state == DetectorState.IDLE


def test_real_dialog_triggers_countdown_then_minigame_active():
    seen = []
    m = LieDetectorMonitor(on_event=seen.append)
    _feed(m, _frame("normal.jpg"), 0.0, 1.0)
    events = _feed(m, _frame("dialog.jpg"), 1.0, 1.0)
    assert [e.state for e in events] == [DetectorState.COUNTDOWN]
    events = _feed(m, _frame("minigame.jpg"), 2.0, 1.0)
    assert DetectorState.ACTIVE in [e.state for e in events]
    assert m.is_active() and [e.state for e in seen][:2] == [DetectorState.COUNTDOWN, DetectorState.ACTIVE]
    status = m.status()
    x, y, w, h = status["arena_roi"]
    assert w >= 380 and h >= 260 and status["sessions"] == 1


def test_minigame_closing_returns_to_idle():
    m = LieDetectorMonitor()
    _feed(m, _frame("dialog.jpg"), 0.0, 0.5)
    _feed(m, _frame("minigame.jpg"), 0.5, 1.0)
    assert m.state == DetectorState.ACTIVE
    _feed(m, _frame("normal.jpg"), 1.5, 3.0)
    assert m.state == DetectorState.IDLE


def test_callback_exception_does_not_break_monitor():
    def boom(_):
        raise RuntimeError("x")
    m = LieDetectorMonitor(on_event=boom)
    _feed(m, _frame("dialog.jpg"), 0.0, 0.5)
    assert m.state == DetectorState.COUNTDOWN


def test_should_pause_combat_states():
    def ev(s):
        return DetectionEvent(0.0, DetectorState.IDLE, s, "")
    assert ev(DetectorState.COUNTDOWN).should_pause_combat()
    assert ev(DetectorState.ACTIVE).should_pause_combat()
    assert not ev(DetectorState.IDLE).should_pause_combat()
    assert not ev(DetectorState.COOLDOWN).should_pause_combat()


class _FakeCombat:
    def __init__(self, running=True, strategy="sweep", fail=0, route_source=None):
        self.running, self.strategy, self.fail = running, strategy, fail
        self.route_source = route_source
        self.stops, self.starts, self.routes = [], [], []

    def stop_session(self, reason):
        self.stops.append(reason)
        self.running = False

    def start_session(self, approved=False, strategy=None, route=None):
        assert approved is True
        if self.fail:
            self.fail -= 1
            raise RuntimeError("需允许控制、游戏前台及有效 M3 导航")
        self.starts.append(strategy)
        self.routes.append(route)
        self.running = True


def _fake_core(combat, **ac):
    import threading
    from src.core import ConsoleCore
    core = SimpleNamespace(cfg={"anticheat": dict({"stop_combat": True, "resume_delay_s": 2.0,
                                                   "resume_timeout_s": 30.0}, **ac)},
                           emitted=[], combat=combat, _resume_lock=threading.RLock(),
                           _resume_at=None, _resume_deadline=None, _resume_strategy=None, _resume_route=None, _resume_pending=False,
                           lie_detector=SimpleNamespace(is_active=lambda: False),
                           mouse=SimpleNamespace(begin=lambda: None, end=lambda: None,
                                                 interrupt=lambda r: None))
    core.emit = core.emitted.append
    for name in ("_on_lie_detector_event", "_anticheat_tick", "_cancel_lie_detector_resume"):
        setattr(core, name, getattr(ConsoleCore, name).__get__(core))
    return core


def _ev(state, old=DetectorState.IDLE):
    return DetectionEvent(0.0, old, state, "m")


@pytest.mark.parametrize("state,running,expect", [
    (DetectorState.COUNTDOWN, True, "lie_detector_countdown"),
    (DetectorState.ACTIVE, True, "lie_detector_active"),
    (DetectorState.IDLE, True, None),
    (DetectorState.ACTIVE, False, None),
])
def test_core_stops_combat_on_lie_detector(state, running, expect):
    core = _fake_core(_FakeCombat(running=running))
    core._on_lie_detector_event(_ev(state))
    assert core.combat.stops == ([expect] if expect else [])
    assert core.emitted[0]["type"] == "lie_detector" and core.emitted[0]["state"] == state.value


def test_core_resumes_same_strategy_after_minigame(monkeypatch):
    import src.core as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy="sweep"))
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    assert core.combat.stops == ["lie_detector_countdown"]
    core._anticheat_tick()
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 1.9
    core._anticheat_tick()
    assert core.combat.starts == []
    clock[0] += 0.2
    core._anticheat_tick()
    assert core.combat.starts == ["sweep"] and not core._resume_pending
    assert core.emitted[-1] == {"type": "lie_detector_resume", "ok": True, "strategy": "sweep", "route": None}


def test_core_resumes_the_same_patrol_route_after_minigame(monkeypatch):
    """指定平台巡逻被测谎打断后必须按原路线恢复，不能退化成全图巡逻。"""
    import src.core as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy="sweep", route_source="P50固定平台"))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 2.1
    core._anticheat_tick()
    assert core.combat.starts == ["sweep"] and core.combat.routes == ["P50固定平台"]
    assert core.emitted[-1]["route"] == "P50固定平台"
    assert core._resume_route is None


def test_core_resume_retries_until_ready_then_gives_up(monkeypatch):
    import src.core as core_mod
    clock = [0.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(fail=2), resume_delay_s=0.0)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    for _ in range(3):
        core._anticheat_tick()
        clock[0] += 1.0
    assert core.combat.starts == ["sweep"]

    core = _fake_core(_FakeCombat(fail=99), resume_delay_s=0.0, resume_timeout_s=3.0)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    for _ in range(6):
        core._anticheat_tick()
        clock[0] += 1.0
    assert core.combat.starts == [] and core._resume_at is None
    assert core.emitted[-1]["type"] == "lie_detector_resume" and core.emitted[-1]["ok"] is False


def test_core_no_resume_when_combat_was_not_running_or_disabled_or_user_stopped():
    core = _fake_core(_FakeCombat(running=False), resume_delay_s=0.0)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    core._anticheat_tick()
    assert core.combat.starts == []

    core = _fake_core(_FakeCombat(), resume_delay_s=0.0, auto_resume=False)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    core._anticheat_tick()
    assert core.combat.starts == []

    core = _fake_core(_FakeCombat(), resume_delay_s=0.0)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    core._cancel_lie_detector_resume()   # 用户手动停止/急停
    core._anticheat_tick()
    assert core.combat.starts == []


def test_countdown_cancelled_without_minigame_still_resumes():
    core = _fake_core(_FakeCombat(strategy=None), resume_delay_s=0.0)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COUNTDOWN))
    core._anticheat_tick()
    assert core.combat.starts == [None]


# ---- 自动通关：鼠标跟随 ----

class _FakeMouse:
    def __init__(self):
        self.moves, self.keys = [], set()

    def client_to_screen(self, hwnd, x, y):
        return None if not hwnd else (x + 100, y + 50)

    def move(self, sx, sy):
        self.moves.append((sx, sy))

    def key_down(self, name):
        return name in self.keys


def _follower(allowed=True, hwnd=7):
    from src.anticheat.mouse import MouseFollower
    backend = _FakeMouse()
    flag = {"allowed": allowed}
    return MouseFollower(lambda: hwnd, lambda: flag["allowed"], "F7", backend), backend, flag


def test_follower_moves_only_while_active_and_dedups():
    f, b, _ = _follower()
    assert not f.follow(10, 20) and b.moves == []
    f.begin()
    assert f.follow(10.4, 20.6) and f.follow(10.2, 21.0) and f.follow(30, 40)
    assert b.moves == [(110, 71), (130, 90)] and f.status()["moves"] == 2
    f.end()
    assert not f.follow(50, 50) and len(b.moves) == 2


def test_follower_respects_allow_control_and_window():
    f, b, flag = _follower(allowed=False)
    f.begin()
    assert not f.follow(10, 10)
    flag["allowed"] = True
    assert f.follow(10, 10)
    f2, b2, _ = _follower(hwnd=0)
    f2.begin()
    assert not f2.follow(10, 10) and b2.moves == []


def test_follower_interrupt_key_stops_round_until_next_game():
    f, b, _ = _follower()
    f.begin()
    f.follow(1, 1)
    b.keys.add("F7")
    assert not f.follow(2, 2)
    b.keys.clear()
    assert not f.follow(3, 3) and f.status()["interrupted"]
    f.end(); f.begin()
    assert f.follow(4, 4) and b.moves == [(101, 51), (104, 54)]


def test_monitor_feeds_tracked_target_to_follower_on_real_frames():
    f, b, _ = _follower()
    m = LieDetectorMonitor(on_event=lambda e: f.begin() if e.state == DetectorState.ACTIVE else None,
                           on_track=f.follow)
    _feed(m, _frame("dialog.jpg"), 0.0, 0.5)
    assert b.moves == []                       # 预告阶段不动鼠标
    _feed(m, _frame("minigame.jpg"), 0.5, 1.0)
    assert b.moves, "小游戏中应移动鼠标"
    x, y = b.moves[-1][0] - 100, b.moves[-1][1] - 50
    assert abs(x - 683) < 25 and abs(y - 373) < 25   # F162帧中白色菱形中心约(683,373)


def test_core_routes_minigame_events_to_mouse():
    calls = []
    core = _fake_core(_FakeCombat())
    core.mouse = SimpleNamespace(begin=lambda: calls.append("begin"), end=lambda: calls.append("end"),
                                 interrupt=lambda r: calls.append("interrupt"))
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    assert calls == ["begin", "end"]
