import json
import logging
import time

import pytest

from src.input.input_driver import InputDriver, SendInputBackend
from src.input.key_audit import KeyAudit, RawKeyboardMonitor


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.0001          # 每次读时钟前进 0.1ms，模拟自旋等待
        return self.t


def backend(gap_ms):
    clock = Clock()
    sent = []

    def send_input(n, inp, size):
        sent.append((round(clock.t, 4), inp._obj.ki.wScan, bool(inp._obj.ki.dwFlags & 2)))
        return 1

    return SendInputBackend(gap_ms, clock=clock, send_input=send_input), sent


def test_gap_spaces_state_changes():
    b, sent = backend(1.0)
    b.send("A", True)
    b.send("LEFT", False)      # 没按着：release_all 式的补发松开，不等待
    b.send("LEFT", True)
    b.send("A", False)
    times = [t for t, _, _ in sent]
    assert times[1] - times[0] < 0.0005
    assert times[2] - times[0] >= 0.001 and times[3] - times[2] >= 0.001
    assert b.down == {"LEFT"}


def test_zero_gap_never_waits():
    b, sent = backend(0)
    for key, down in (("A", True), ("LEFT", True), ("A", False), ("LEFT", False)):
        b.send(key, down)
    times = [t for t, _, _ in sent]
    assert max(times) - min(times) < 0.0005 and b.down == set()


def test_driver_release_all_keeps_sending_keyups():
    b, sent = backend(1.0)
    driver = InputDriver({"left": "LEFT", "attack": "A", "jump": "ALT"}, b, gate=lambda: True)
    driver.key_down("left")
    driver.release_all()
    assert not driver.active and b.down == set()
    assert {(scan, up) for _, scan, up in sent[1:]} == {(0x4B, True), (0x1E, True), (0x38, True)}


def test_audit_describes_sendinput_and_dumps_injected(tmp_path, caplog):
    b, _ = backend(1.5)
    raw = type("Raw", (), {"recent": lambda self, since: [
        {"t": 9.0, "src": "injected", "key": "LEFT", "down": False, "repeat": False}],
        "device_down": lambda self: set(), "stop": lambda self: None})()
    audit = KeyAudit(b, raw, dump_dir=tmp_path, perf=lambda: 10.0)
    b.down.add("RIGHT")
    audit.snapshot("按住right 1.2s 不动（撞墙或卡住）")
    msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert "输入方式 SendInput（相邻按键间隔 1.5ms）" in msgs[0]
    assert any("LEFT 按0/重复0/松1" in m for m in msgs)
    assert '"input": "sendinput"' in next(tmp_path.glob("*.json")).read_text(encoding="utf-8")


def repeat_backend():
    clock = Clock()
    sent = []

    def send_input(n, inp, size):
        sent.append((inp._obj.ki.wScan, bool(inp._obj.ki.dwFlags & 2)))
        return 1

    b = SendInputBackend(0, clock=clock, send_input=send_input, repeat=(0.5, 0.033), autostart=False)
    return b, sent, clock


def test_repeat_only_last_pressed_key_after_delay():
    b, sent, clock = repeat_backend()
    b.send("LEFT", True)
    t0 = clock.t
    assert b._repeat_step(t0 + 0.4) == pytest.approx(0.1, abs=0.002)   # 延迟未到
    assert not [s for s in sent[1:]]
    b._repeat_step(t0 + 0.5)
    b._repeat_step(t0 + 0.533)
    assert sent[1:] == [(0x4B, False), (0x4B, False)] and b.repeats == 2
    b.send("A", True)                     # 新按下的键接管重复
    t1 = clock.t
    b._repeat_step(t1 + 0.1)
    assert b.repeats == 2
    b._repeat_step(t1 + 0.5)
    assert sent[-1] == (0x1E, False)
    b.send("A", False)                    # 最后按下的键松开就停，LEFT 不再接着重复
    assert b._repeat_step(t1 + 5) is None and "LEFT" in b.down


def test_releasing_other_key_keeps_repeat_and_late_tick_does_not_burst():
    b, sent, clock = repeat_backend()
    b.send("A", True)
    b.send("LEFT", True)
    b.send("A", False)
    t0 = clock.t
    b._repeat_step(t0 + 3.0)              # 很久才轮到：只补一次，不连发追赶
    b._repeat_step(t0 + 3.001)
    assert b.repeats == 1 and sent[-1] == (0x4B, False)


def test_repeat_thread_sends_and_close_stops():
    sent = []

    def send_input(n, inp, size):
        sent.append(inp._obj.ki.wScan)
        return 1

    b = SendInputBackend(0, send_input=send_input, repeat=(0.02, 0.01))
    b.send("LEFT", True)
    deadline = time.perf_counter() + 2
    while b.repeats < 3 and time.perf_counter() < deadline:
        time.sleep(0.01)
    b.close()
    assert b.repeats >= 3 and not b._thread.is_alive()


def test_audit_describes_repeat_and_raw_marks_injected_repeat(tmp_path, caplog):
    b, _, _ = repeat_backend()
    b.repeats = 7
    audit = KeyAudit(b, None, dump_dir=tmp_path, perf=lambda: 10.0)
    audit.snapshot("按住left 1.2s 不动（撞墙或卡住）")
    msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert "模拟自动重复 500ms/33.0ms，已补发 7 次" in msgs[0]
    assert json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))["sendinput_repeat"] == [500.0, 33.0]
    raw = RawKeyboardMonitor()
    raw.on_key(0, 0x4B, RawKeyboardMonitor.RI_KEY_E0)
    raw.on_key(0, 0x4B, RawKeyboardMonitor.RI_KEY_E0)
    assert [e["repeat"] for e in raw.events] == [False, True] and raw.device_down() == set()


def test_repeat_timing_from_windows_settings(monkeypatch):
    import src.input.key_audit as ka
    monkeypatch.setattr(ka, "keyboard_settings", lambda: {"repeat_delay_ms": 500, "repeat_speed_index": 31})
    delay, interval = ka.repeat_timing()
    assert delay == 0.5 and interval == pytest.approx(1 / 30)
