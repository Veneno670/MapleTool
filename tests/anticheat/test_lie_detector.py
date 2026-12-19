"""M6 测谎检测：真实 F162 帧（1366×690 场景裁剪）回放、节流、事件与战斗停止接线。"""
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.anticheat.detector import DetectionEvent, LieDetectorMonitor
from src.anticheat.tracker.state_machine import DetectorState

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "m6"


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
    def __init__(self, running=True, strategy="sweep", route_source=None):
        self.running, self.strategy = running, strategy
        self.route_source = route_source
        self.stops, self.starts, self.routes = [], [], []
        self.paused, self.pauses, self.resumes = None, [], 0

    def stop_session(self, reason):
        self.stops.append(reason)
        self.running, self.paused = False, None

    def pause(self, reason):
        if not self.running or self.paused:
            return False
        self.paused = reason
        self.pauses.append(reason)
        return True

    def resume(self):
        if not self.running or not self.paused:
            return False
        self.paused = None
        self.resumes += 1
        return True

    def start_session(self, approved=False, strategy=None, route=None):
        """测谎后只继续原会话、从不重新启动；记下来供断言。"""
        assert approved is True
        self.starts.append(strategy)
        self.routes.append(route)
        self.running = True


def _fake_core(combat, **ac):
    import threading
    from src.core import ConsoleCore
    core = SimpleNamespace(cfg={"anticheat": dict({"stop_combat": True, "resume_delay_s": 2.0}, **ac)},
                           emitted=[], combat=combat, _resume_lock=threading.RLock(),
                           _resume_at=None, _paused_by_detector=False, _announce_hold_until=None,
                           lie_detector=SimpleNamespace(is_active=lambda: False),
                           mouse=SimpleNamespace(begin=lambda: None, end=lambda: None,
                                                 interrupt=lambda r: None),
                           releases=[], confirm=None, capture=SimpleNamespace(get_frame=lambda: None))
    core.driver = SimpleNamespace(release_all=lambda: core.releases.append(1))
    core.emit = core.emitted.append
    for name in ("_on_lie_detector_event", "_anticheat_tick", "_cancel_lie_detector_resume",
                 "_pause_for_lie_detector", "_confirm_tick", "cancel_auto_resume", "resume_status"):
        setattr(core, name, getattr(ConsoleCore, name).__get__(core))
    return core


def _ev(state, old=DetectorState.IDLE, transient=False):
    return DetectionEvent(0.0, old, state, "m", transient=transient)


def _real_minigame(core):
    """无预告直接出现的真实小游戏：IDLE→ACTIVE→COOLDOWN（达到最短帧数）→IDLE。"""
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))


def test_media_receives_detector_states_and_failure_does_not_block_combat_pause():
    calls=[]
    core=_fake_core(_FakeCombat())
    core.detector_media=SimpleNamespace(on_state=lambda state,stamp:calls.append((state,stamp)))
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    assert calls == [('COUNTDOWN',0.)]
    assert core.combat.pauses == ['lie_detector_pause']
    def broken(*args):raise OSError('media failure')
    core=_fake_core(_FakeCombat())
    core.detector_media=SimpleNamespace(on_state=broken)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    assert core.combat.pauses == ['lie_detector_pause']


@pytest.mark.parametrize("state,running,expect", [
    (DetectorState.COUNTDOWN, True, "lie_detector_pause"),
    (DetectorState.IDLE, True, None),
    (DetectorState.ACTIVE, False, None),
])
def test_core_pauses_combat_on_lie_detector(state, running, expect):
    core = _fake_core(_FakeCombat(running=running))
    core._on_lie_detector_event(_ev(state))
    assert core.combat.pauses == ([expect] if expect else []) and core.combat.stops == []
    assert core.emitted[0]["type"] == "lie_detector" and core.emitted[0]["state"] == state.value


def test_core_resumes_same_session_after_minigame(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy="sweep"))
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    assert core.combat.pauses == ["lie_detector_pause"] and core.combat.stops == []
    core._anticheat_tick()
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 1.9
    core._anticheat_tick()
    assert core.combat.resumes == 0 and core.resume_status()["pending"]
    clock[0] += 0.2
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core.combat.starts == [] and not core.resume_status()["pending"]
    assert core.emitted[-1] == {"type": "lie_detector_resume", "ok": True, "strategy": "sweep", "route": None}


def test_core_resume_reports_the_patrol_route(monkeypatch):
    """指定平台巡逻被测谎暂停后继续的是同一路线，状态和事件里都报告路线名。"""
    import src.anticheat.control as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy="sweep", route_source="P50固定平台"))
    _real_minigame(core)
    assert core.resume_status()["route"] == "P50固定平台"
    clock[0] += 2.1
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core.emitted[-1]["route"] == "P50固定平台"


def test_core_reports_failure_when_session_ended_during_pause():
    core = _fake_core(_FakeCombat(), resume_delay_s=0.0)
    _real_minigame(core)
    core.combat.running = False          # 暂停期间会话已结束（不经取消恢复）
    core._anticheat_tick()
    assert core.combat.resumes == 0 and core._resume_at is None
    assert core.emitted[-1]["type"] == "lie_detector_resume" and core.emitted[-1]["ok"] is False


def test_core_no_resume_when_combat_was_not_running_or_disabled_or_user_stopped():
    core = _fake_core(_FakeCombat(running=False), resume_delay_s=0.0)
    _real_minigame(core)
    core._anticheat_tick()
    assert core.combat.resumes == 0 and core.combat.pauses == []

    core = _fake_core(_FakeCombat(), resume_delay_s=0.0, auto_resume=False)
    _real_minigame(core)
    core._anticheat_tick()
    assert core.combat.resumes == 0 and core.combat.stops == ["lie_detector_active"]

    core = _fake_core(_FakeCombat(), resume_delay_s=0.0)
    _real_minigame(core)
    core._cancel_lie_detector_resume()   # 用户手动停止/急停
    core._anticheat_tick()
    assert core.combat.resumes == 0


def test_transient_pulse_pauses_then_continues_the_same_session():
    """几帧的瞬时误触发：先暂停（松键），状态机判定误触发后原会话继续，不停止也不重启。"""
    core = _fake_core(_FakeCombat(strategy="sweep", route_source="多多平台巡逻"), resume_delay_s=0.0)
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    assert core.combat.pauses == ["lie_detector_pause"] and core.combat.stops == []
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE, transient=True))
    assert core.combat.resumes == 1 and core.combat.running and core.combat.paused is None
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    core._anticheat_tick()
    assert core.combat.stops == [] and core.combat.resumes == 1 and not core.resume_status()["pending"]
    assert {"type": "lie_detector_resume", "ok": True, "transient": True} in core.emitted


def test_real_minigame_without_countdown_stays_paused_then_continues(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy="sweep", route_source="多多平台巡逻"))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    assert core.combat.stops == [] and core.combat.paused == "lie_detector_pause"
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))
    assert core.combat.stops == [] and core.combat.resumes == 0
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 2.1
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core.combat.stops == [] and core.combat.starts == []


def test_user_stop_during_pause_does_not_resume():
    core = _fake_core(_FakeCombat())
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core.combat.stop_session("user_stop")
    core._cancel_lie_detector_resume()
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE, transient=True))
    assert core.combat.resumes == 0 and not core.combat.running


def test_monitor_marks_three_frame_pulse_transient():
    """状态机 3 帧即丢失的会话标记为 transient；达到最短帧数的结束不标记。"""
    from src.anticheat.tracker.state_machine import StateMachineResult
    m = LieDetectorMonitor()
    results = iter([
        (DetectorState.ACTIVE, False), (DetectorState.COOLDOWN, False),
        (DetectorState.ACTIVE, False), (DetectorState.COOLDOWN, True)])

    def update(frame, timestamp=None):
        state, exited = next(results)
        old = m.sm.state
        m.sm.state = state
        m.sm.on_state_change(old, state)
        return StateMachineResult(state=state, frame_idx=0, fps=0., track_result=None, target_shape="",
                                  session_frames=0, session_duration=0., just_entered_active=False,
                                  just_exited_active=exited, message="")

    m.sm.update = update
    m.sm.on_state_change = m._on_state_change
    events = [e for t in range(4) for e in m.check_frame(np.zeros((8, 8, 3), np.uint8), float(t))]
    assert [(e.state, e.transient) for e in events] == [
        (DetectorState.ACTIVE, False), (DetectorState.COOLDOWN, True),
        (DetectorState.ACTIVE, False), (DetectorState.COOLDOWN, False)]


def test_countdown_cancelled_without_minigame_still_resumes(monkeypatch):
    """预告后没认出小游戏：保持暂停到 announce_hold_s，之后继续原会话。"""
    import src.anticheat.control as core_mod
    clock = [100.0]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core = _fake_core(_FakeCombat(strategy=None), resume_delay_s=0.0, announce_hold_s=30.0)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COUNTDOWN))
    core._anticheat_tick()
    assert core.combat.resumes == 0
    clock[0] += 30.1
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core.combat.starts == []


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


def test_monitor_hands_tracker_uncertainty_to_follower():
    """11-29 拿不准先不跟：检测线程把跟踪器的 (候选分歧 px, 置信度) 随坐标交给鼠标跟随。"""
    got = []
    m = LieDetectorMonitor(on_track=lambda x, y, unc=None: got.append(unc))
    _feed(m, _frame("dialog.jpg"), 0.0, 0.5)
    _feed(m, _frame("minigame.jpg"), 0.5, 1.0)
    assert got and all(u is None or (len(u) == 2 and u[0] >= 0 and 0 <= u[1] <= 1) for u in got)
    assert any(u is not None for u in got)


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


def test_real_frames_minigame_flash_is_transient_and_full_game_is_not():
    """真实帧：小游戏画面只闪 3 帧 → YOLO 版启动准入 0.2s 节流，不触发；持续显示后关闭 → 非 transient。"""
    seen = []
    m = LieDetectorMonitor(on_event=seen.append, idle_fps=30, active_fps=30)
    _feed(m, _frame("normal.jpg"), 0.0, 0.5)
    _feed(m, _frame("minigame.jpg"), 0.5, 3 / 30)
    _feed(m, _frame("normal.jpg"), 0.6, 2.0)
    assert seen == []

    _feed(m, _frame("minigame.jpg"), 3.0, 2.0)
    _feed(m, _frame("normal.jpg"), 5.0, 2.0)
    ended = [e for e in seen if e.old_state == DetectorState.ACTIVE]
    assert len(ended) == 1 and not ended[0].transient


def test_console_log_line_for_transient_pulse():
    from src.ui.event_mapping import normalize_event
    event = normalize_event({"ts": "00:43:29.830", "type": "lie_detector_resume", "ok": True, "transient": True}, 0.)
    line = event.payload['message']
    assert "瞬时误触发" in line and "strategy" not in line


# ---- 暂停模式 + 测谎通过弹窗确认 ----

import cv2
from src.anticheat.confirm import PassDialogConfirm
from src.common.config import ROOT as _ROOT

PASS_TEMPLATE = _ROOT / "data/templates/anticheat/pass_dialog.png"
PASS_FRAME = _ROOT / "tests/fixtures/m6/pass_dialog_frame.jpg"


def test_pass_dialog_button_located_on_real_frame():
    confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: True, {})
    frame = cv2.imread(str(PASS_FRAME))
    assert frame.shape[:2] == (768, 1366)
    assert confirm.find(frame) == (684, 377) or confirm.find(frame) is not None
    assert confirm.last_score > .95
    normal = cv2.imread(str(_ROOT / "tests/fixtures/m6/normal.jpg"))
    assert confirm.find(normal) is None


def test_pass_dialog_esc_after_delay_and_single_retry_if_still_visible():
    frame = cv2.imread(str(PASS_FRAME))
    blank = np.zeros_like(frame)
    presses = []
    rng = SimpleNamespace(uniform=lambda a, b: 1.2)
    confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: presses.append(1) or True,
                                {"confirm_esc_delay_s": [1.0, 1.5], "confirm_esc_retry_s": [1.2, 1.5],
                                 "confirm_esc_max_attempts": 2, "confirm_esc_wait_s": 2.0}, rng)
    assert confirm.method == "esc"
    confirm.start(0.)
    assert confirm.tick(blank, 0.1) is None and presses == []      # 弹窗尚未出现
    assert confirm.tick(frame, 0.2) is None and presses == []      # 出现：定在 1.4s 按
    assert confirm.tick(frame, 1.3) is None and presses == []
    assert confirm.tick(frame, 1.4) is None and presses == [1]
    assert confirm.tick(frame, 2.0) is None and presses == [1]     # 重试间隔未到
    assert confirm.tick(frame, 2.65) is None and presses == [1, 1] # 补按第 2 次 ESC
    assert confirm.tick(blank, 2.8) == "confirmed" and confirm.esc_sent and confirm.esc_attempts == 2


def test_pass_dialog_esc_retries_send_when_blocked_and_reports_unconfirmed():
    frame = cv2.imread(str(PASS_FRAME))
    sent = iter([False, True])
    presses = []
    confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: presses.append(1) or next(sent),
                                {"confirm_esc_delay_s": 1.0, "confirm_esc_max_attempts": 1,
                                 "confirm_esc_wait_s": 2.0})
    confirm.start(0.)
    confirm.tick(frame, 0.)
    assert confirm.tick(frame, 1.0) is None and not confirm.esc_sent   # 没发出去
    assert confirm.tick(frame, 1.1) is None and confirm.esc_sent       # 下一帧补发成功
    assert confirm.tick(frame, 2.5) is None
    assert confirm.tick(frame, 3.2) == "unconfirmed" and len(presses) == 2


def test_pass_dialog_esc_requires_keyboard():
    with pytest.raises(ValueError):
        PassDialogConfirm(PASS_TEMPLATE, None, {})


def test_pass_dialog_timeout_when_it_never_appears():
    confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: pytest.fail("no dialog"),
                                {"confirm_watch_s": 1.})
    confirm.start(0.)
    blank = np.zeros((768, 1366, 3), np.uint8)
    assert confirm.tick(blank, .5) is None
    assert confirm.tick(blank, 1.1) == "timeout"


def _pause_core(combat, frames, **ac):
    core = _fake_core(combat, resume_delay_s=0., **ac)
    presses = []
    core.confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: presses.append(1) or True,
                                     {"confirm_esc_delay_s": 0., "confirm_esc_retry_s": 0.1,
                                      "confirm_esc_max_attempts": 2, "confirm_esc_wait_s": 1.0})
    feed = iter(frames)
    core.capture = SimpleNamespace(get_frame=lambda: SimpleNamespace(image=next(feed)))
    return core, presses


def test_minigame_pauses_releases_keys_confirms_dialog_then_continues_same_session(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    frame = cv2.imread(str(PASS_FRAME)); blank = np.zeros_like(frame)
    combat = _FakeCombat(strategy="sweep", route_source="P38单平台")
    core, presses = _pause_core(combat, [frame, frame, blank, blank], confirm_resume_delay_s=0.5)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    assert core.releases and combat.paused == "lie_detector_pause" and combat.stops == []
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    assert combat.running and combat.stops == []          # 测谎期间不停止会话
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    assert core.resume_status()["pending"]
    core._anticheat_tick()                                # 首次看见弹窗，约定 0s 后按 ESC
    core._anticheat_tick()                                # 发送第 1 次 ESC
    assert presses == [1] and combat.resumes == 0
    core._anticheat_tick()                                # 弹窗消失：确认完成，等 0.5s
    assert {"type": "lie_detector_confirm", "result": "confirmed", "attempts": 1,
            "method": "esc", "esc": True} in core.emitted
    assert combat.resumes == 0
    clock[0] += .6
    core._anticheat_tick()
    assert combat.resumes == 1 and combat.paused is None and combat.starts == [] and combat.stops == []
    assert core.emitted[-1]["type"] == "lie_detector_resume" and core.emitted[-1]["route"] == "P38单平台"


def test_unconfirmed_dialog_stops_session_instead_of_resuming(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    frame = cv2.imread(str(PASS_FRAME))
    combat = _FakeCombat(strategy="sweep", route_source="P18单平台")
    core, presses = _pause_core(combat, [frame] * 6)
    _real_minigame(core)
    core._anticheat_tick()                                # 看见弹窗
    core._anticheat_tick()                                # 第 1 次 ESC
    clock[0] += 0.2
    core._anticheat_tick()                                # 第 2 次 ESC
    clock[0] += 1.5
    core._anticheat_tick()                                # 仍未消失 -> unconfirmed -> 立即停巡逻
    assert combat.stops == ["lie_confirm_unconfirmed"] and combat.resumes == 0


def test_keys_released_on_lie_detector_even_without_patrol():
    core, _ = _pause_core(_FakeCombat(running=False), [])
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    assert core.releases and core.combat.pauses == []


def test_cancel_resume_while_paused_ends_the_session():
    core, _ = _pause_core(_FakeCombat(), [])
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    assert core.resume_status()["pending"]
    core.cancel_auto_resume()
    assert core.combat.stops == ["auto_resume_cancelled"] and not core.resume_status()["pending"]


def test_transient_pulse_in_pause_mode_continues_without_waiting():
    core, clicks = _pause_core(_FakeCombat(), [])
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE, transient=True))
    assert core.combat.resumes == 1 and not core.confirm.watching and clicks == []


def test_transient_after_countdown_keeps_pause_until_hold_expires(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core, _ = _pause_core(_FakeCombat(), [], announce_hold_s=30.)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE, transient=True))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 20.
    core._anticheat_tick()
    assert core.combat.resumes == 0 and core.combat.paused == "lie_detector_pause"
    clock[0] += 10.5
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core.combat.paused is None


def test_countdown_without_recognized_minigame_keeps_pause_until_hold_expires(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core, _ = _pause_core(_FakeCombat(), [], announce_hold_s=30.)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    clock[0] += 5.
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COUNTDOWN))
    clock[0] += 5.
    core._anticheat_tick()
    assert core.combat.resumes == 0
    clock[0] += 21.
    core._anticheat_tick()
    assert core.combat.resumes == 1


def test_minigame_found_again_during_hold_resumes_after_it_completes(monkeypatch):
    import src.anticheat.control as core_mod
    clock = [100.]
    monkeypatch.setattr(core_mod.time, "perf_counter", lambda: clock[0])
    core, _ = _pause_core(_FakeCombat(), [], announce_hold_s=30.)
    core.confirm = None
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN))
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE, transient=True))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    clock[0] += 2.
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))                    # 重新认到
    clock[0] += 12.
    core._on_lie_detector_event(_ev(DetectorState.COOLDOWN, DetectorState.ACTIVE))  # 真正完成
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.COOLDOWN))
    core._anticheat_tick()
    assert core.combat.resumes == 1 and core._announce_hold_until is None


def _recording_loops(core):
    calls = []
    core.perception = SimpleNamespace(set_lie_detector=lambda active, **kw: calls.append(('perception', active, kw)))
    core.vision = SimpleNamespace(set_lie_detector=lambda active, fps: calls.append(('vision', active, fps)))
    return calls


def test_recognition_throttled_from_countdown_until_back_to_idle():
    core = _fake_core(_FakeCombat(), tracking_fps_during_test=5,
                      localization_fps_during_test=10)
    calls = _recording_loops(core)
    for event in (_ev(DetectorState.COUNTDOWN), _ev(DetectorState.ACTIVE, DetectorState.COUNTDOWN),
                  _ev(DetectorState.COOLDOWN, DetectorState.ACTIVE), _ev(DetectorState.IDLE, DetectorState.COOLDOWN)):
        core._on_lie_detector_event(event)
    perception = [(active, kw) for name, active, kw in calls if name == 'perception']
    vision = [(active, fps) for name, active, fps in calls if name == 'vision']
    assert [a for a, _ in perception] == [True, True, True, False]
    assert all(kw == {'pause_mobs': True, 'tracking_fps': 5.} for _, kw in perception)
    assert vision == [(True, 10.), (True, 10.), (True, 10.), (False, 10.)]
    # 瞬时误触发也随状态立即恢复
    calls.clear()
    core._on_lie_detector_event(_ev(DetectorState.ACTIVE))
    core._on_lie_detector_event(_ev(DetectorState.IDLE, DetectorState.ACTIVE, transient=True))
    assert [(name, active) for name, active, _ in calls] == [('perception', True), ('vision', True),
                                                             ('perception', False), ('vision', False)]


def test_lie_detector_recognition_options_can_be_disabled():
    core = _fake_core(_FakeCombat(), pause_mob_detection=False)
    calls = _recording_loops(core)
    core._on_lie_detector_event(_ev(DetectorState.COUNTDOWN))
    assert calls == [('perception', True, {'pause_mobs': False, 'tracking_fps': 0.}), ('vision', True, 0.)]


def test_mouse_trace_saved_per_game(tmp_path):
    import json

    from src.anticheat.mouse import MouseFollower

    backend = SimpleNamespace(key_down=lambda name: False, client_to_screen=lambda h, x, y: (x + 100, y + 50),
                              cursor=lambda: (7, 8), move=lambda x, y: None)
    follower = MouseFollower(lambda: 1, lambda: True, "F7", backend, tmp_path / "trace")
    follower.begin()
    assert follower.follow(10.26, 20.0) and follower.follow(10.26, 20.0)
    follower.end()
    follower.end()
    files = list((tmp_path / "trace").glob("*.jsonl"))
    assert len(files) == 1
    head, first, second = [json.loads(l) for l in files[0].read_text(encoding="utf-8").splitlines()]
    assert head == {"backend": "SimpleNamespace"}
    assert first["target"] == [10.3, 20.0] and first["screen"] == [110, 70]
    assert first["cursor"] == [7, 8] and first["moved"] is True and second["moved"] is False


def test_mouse_trace_disabled_without_directory(tmp_path):
    from src.anticheat.mouse import MouseFollower

    backend = SimpleNamespace(key_down=lambda name: False, client_to_screen=lambda h, x, y: (x, y),
                              move=lambda x, y: None)
    follower = MouseFollower(lambda: 1, lambda: True, "F7", backend)
    follower.begin()
    assert follower.follow(1, 2)
    follower.end()
    assert not list(tmp_path.iterdir())


def test_countdown_entry_warms_up_tracker_once_and_survives_failure(monkeypatch):
    m = LieDetectorMonitor()
    calls = []
    monkeypatch.setattr(m.sm.tracker, 'warm_up', lambda: calls.append(1), raising=False)
    _feed(m, _frame("normal.jpg"), 0.0, 1.0)
    assert calls == []
    _feed(m, _frame("dialog.jpg"), 1.0, 1.0)
    assert m.state == DetectorState.COUNTDOWN and calls == [1]

    m = LieDetectorMonitor()
    def broken():
        raise RuntimeError("boom")
    monkeypatch.setattr(m.sm.tracker, 'warm_up', broken, raising=False)
    _feed(m, _frame("dialog.jpg"), 0.0, 0.5)
    _feed(m, _frame("minigame.jpg"), 0.5, 1.0)
    assert m.state == DetectorState.ACTIVE


def test_warmup_arena_sample_produces_detections():
    pytest.importorskip('ultralytics')
    from src.anticheat.tracker.yolo_tracker import WARMUP_ARENA, YoloShapeDetector
    assert WARMUP_ARENA.exists()
    assert YoloShapeDetector().warm_up() >= 5


def test_mouse_follow_disconnect_callback_does_not_deadlock():
    from src.anticheat.mouse import MouseFollower
    from src.input.input_driver import InputBlocked

    interrupted = []
    holder = {}

    class DisconnectingBackend:
        def client_to_screen(self, hwnd, x, y):
            return (x, y)

        def key_down(self, key):
            return False

        def move(self, x, y):
            # 模拟 ESP32 串口在移动瞬间断开 → 同步触发 emergency_stop → mouse.interrupt()
            holder["mouse"].interrupt("串口断开")
            interrupted.append(True)
            raise InputBlocked("ESP32 已断开")

    mouse = MouseFollower(lambda: 1, lambda: True, "F7", DisconnectingBackend())
    holder["mouse"] = mouse
    mouse.begin()
    assert mouse.follow(100, 100) is False
    assert interrupted == [True] and mouse.interrupted and "断开" in mouse.last_error


def test_pass_dialog_confirm_terminates_when_esc_blocked_or_frames_missing():
    frame = cv2.imread(str(PASS_FRAME))
    confirm = PassDialogConfirm(PASS_TEMPLATE, lambda: False,
                                {"confirm_watch_s": 2.0, "confirm_esc_delay_s": 0.5,
                                 "confirm_esc_max_attempts": 1, "confirm_esc_wait_s": 1.0})
    confirm.start(0.)
    assert confirm.tick(None, 1.0) is None
    assert confirm.tick(None, 2.5) == "timeout"
    confirm.start(10.)
    assert confirm.tick(frame, 10.) is None
    assert confirm.tick(frame, 10.6) is None
    assert confirm.tick(frame, 20.0) == "unconfirmed"


def test_cancel_lie_detector_resume_cancels_pending_confirm():
    combat = _FakeCombat(strategy="sweep")
    core, _ = _pause_core(combat, [])
    core.confirm.start(0.)
    assert core.confirm.watching
    core._cancel_lie_detector_resume()
    assert not core.confirm.watching
