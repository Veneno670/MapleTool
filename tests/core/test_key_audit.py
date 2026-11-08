import json
import logging

from src.input.esp32_hid import CMD_PONG, SYNC, Esp32Hid, Pong, parse_pong
from src.input.key_audit import KeyAudit, RawKeyboardMonitor, key_name, summarize


def pong_bytes(status, watchdog=0, nonce=1):
    body = bytes((CMD_PONG, 1, nonce, status, watchdog))
    x = 0
    for b in body:
        x ^= b
    return bytes((SYNC, *body, x))


class FakeDevice:
    def __init__(self):
        self.down = set()
        self.last_pong = None
        self.pings = 0
        self.on_pong = self.audit = None

    def ping_soon(self):
        self.pings += 1


class FakeRaw:
    def __init__(self):
        self.keys = set()

    def device_down(self):
        return set(self.keys)

    def stop(self):
        pass


def pong(holding):
    return Pong(1, 1, True, holding, 2)


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_parse_pong_reads_holding_and_watchdog():
    p = parse_pong(pong_bytes(0x03, watchdog=7))
    assert p.usb_mounted and p.holding and p.watchdog == 7
    assert not parse_pong(pong_bytes(0x01)).holding


def test_parse_pong_reads_report_fail_count():
    p = parse_pong(pong_bytes(0x03 | (5 << 2)))
    assert p.holding and p.usb_mounted and p.fails == 5
    assert parse_pong(pong_bytes(0xFF)).fails == 63


def test_new_report_failures_warn_and_dump(tmp_path, caplog):
    device = FakeDevice()
    audit = KeyAudit(device, None, dump_dir=tmp_path)
    audit.on_pong(Pong(2, 1, True, False, 0, 62))      # 第一次握手只记基线
    assert not [m for m in warnings(caplog) if "发送失败" in m]
    audit.on_pong(Pong(2, 1, True, False, 0, 62))
    audit.on_pong(Pong(2, 1, True, False, 0, 1))       # 62 → 1：跨过 64 回绕，新增 3 次
    msgs = [m for m in warnings(caplog) if "发送失败" in m and "累计" in m]
    assert len(msgs) == 1 and "固件 USB 报告发送失败 3 次" in msgs[0]
    dump = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert dump["reason"] == "固件 USB 报告发送失败 3 次"


def test_device_tracks_keys_sent_and_release_all_clears():
    device = Esp32Hid(open_serial=None, candidate_ports=lambda: [])
    device.send("left", False)
    assert device.down == set()
    device._ser = object()
    device._write = lambda ser, data: None
    device.send("left", True)
    device.send("A", True)
    device.send("left", False)
    assert device.down == {"A"}
    device.release_all()
    assert device.down == set()


def test_raw_monitor_tracks_only_esp32_device():
    raw = RawKeyboardMonitor()
    raw._names = {11: r"\\?\HID#VID_303A&PID_1001#x", 22: r"\\?\HID#VID_046D&PID_C31C#y"}
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0)          # LEFT 按下
    raw.on_key(22, 0x1E, 0)                                     # 别的键盘按 A
    raw.on_key(0, 0x4D, RawKeyboardMonitor.RI_KEY_E0)           # SendInput 注入，忽略
    assert raw.device_down() == {"LEFT"}
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0 | RawKeyboardMonitor.RI_KEY_BREAK)
    assert raw.device_down() == set()
    assert key_name(0x38, False) == "ALT" and key_name(0x4D, True) == "RIGHT"


def test_firmware_stuck_is_reported_after_two_pongs_then_cleared(caplog):
    caplog.set_level(logging.INFO)
    device, raw = FakeDevice(), FakeRaw()
    audit = KeyAudit(device, raw, clock=iter(range(100)).__next__)
    assert device.on_pong == audit.on_pong and device.audit is audit
    raw.keys = {"LEFT"}
    audit.on_pong(pong(True))
    assert warnings(caplog) == []
    audit.on_pong(pong(True))
    audit.on_pong(pong(True))
    msgs = warnings(caplog)
    assert len(msgs) == 1
    assert "固件仍有键按着" in msgs[0] and "Windows 仍收到 ESP32 按着 [LEFT]" in msgs[0]
    raw.keys = set()
    audit.on_pong(pong(False))
    assert "恢复一致" in warnings(caplog)[-1]


def test_matching_states_and_short_races_stay_quiet(caplog):
    device, raw = FakeDevice(), FakeRaw()
    audit = KeyAudit(device, raw)
    device.down, raw.keys = {"RIGHT"}, {"RIGHT"}
    audit.on_pong(pong(True))
    device.down = {"left"}                 # 程序刚按下，Windows 还没收到：只出现一次不告警
    audit.on_pong(pong(True))
    raw.keys = {"LEFT"}
    audit.on_pong(pong(True))
    assert warnings(caplog) == []


def test_game_side_case_only_snapshot_shows_all_released(caplog):
    device, raw = FakeDevice(), FakeRaw()
    device.last_pong = (pong(False), 0.0)
    audit = KeyAudit(device, raw, clock=lambda: 0.4)
    audit.snapshot("按住right 1.2s 不动（撞墙或卡住）")
    assert device.pings == 1
    first = warnings(caplog)[-1]
    assert "按键快照（按住right" in first and "固件 无按键（0.40s 前" in first
    audit.on_pong(pong(False))
    fresh = warnings(caplog)[-1]
    assert "最新握手" in fresh and "Windows 从 ESP32 收到按着 []" in fresh


def test_without_raw_monitor_windows_is_marked_unmonitored(caplog):
    device = FakeDevice()
    audit = KeyAudit(device, None)
    audit.snapshot("x")
    assert "固件 未知" in warnings(caplog)[-1] and "未监听" in warnings(caplog)[-1]


def esp32_raw():
    raw = RawKeyboardMonitor()
    raw._names = {11: r"\\?\HID#VID_303A&PID_1001#x"}
    return raw


def test_raw_events_keep_repeats_fake_shift_and_injected():
    raw = esp32_raw()
    E0, BRK = RawKeyboardMonitor.RI_KEY_E0, RawKeyboardMonitor.RI_KEY_BREAK
    raw.on_key(11, 0x2A, E0, vkey=0xFF, t=1.0)          # NumLock 假 Shift
    raw.on_key(11, 0x4B, E0, vkey=0x25, t=1.001)
    raw.on_key(11, 0x4B, E0, vkey=0x25, t=1.5)          # 自动重复
    raw.on_key(11, 0x4B, E0 | BRK, vkey=0x25, t=2.0)
    raw.on_key(0, 0x4D, E0, vkey=0x27, t=2.1)           # SendInput 注入
    events = raw.recent(1.2)
    assert [(e["src"], e["key"], e["down"], e["repeat"]) for e in events] == [
        ("esp32", "LEFT", True, True), ("esp32", "LEFT", False, False), ("injected", "RIGHT", True, False)]
    assert raw.device_down() == {"SC2AE0"}               # 假 Shift 没收到松开就会留在这里
    assert "LEFT 按1/重复1/松1" in summarize(raw.recent(0)) and "SC2AE0 按1" in summarize(raw.recent(0))


def test_dump_writes_window_once_per_episode(tmp_path, caplog):
    raw = esp32_raw()
    now = [100.0]
    device = FakeDevice()
    audit = KeyAudit(device, raw, dump_dir=tmp_path, window_s=10, perf=lambda: now[0])
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0, t=85.0)       # 窗口外
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0, t=95.0)
    audit.on_driver_key("left", True, 94.9)
    audit.on_driver_key("left", False, 96.0)
    audit.snapshot("按住right 1.2s 不动（撞墙或卡住）")
    files = list(tmp_path.glob("*-key_events.json"))
    assert len(files) == 1
    doc = json.loads(files[0].read_text(encoding="utf-8"))
    assert [e["t"] for e in doc["raw"]] == [-5.0]
    assert [(e["key"], e["down"], e["t"]) for e in doc["program"]] == [("left", True, -5.1), ("left", False, -4.0)]
    assert "keyboard" in doc and doc["reason"].startswith("按住right")
    assert any("按键事件已导出" in m for m in warnings(caplog))
    now[0] = 105.0
    audit.snapshot("again")                                          # 同一段卡住不重复导出
    assert len(list(tmp_path.glob("*-key_events.json"))) == 1
    now[0] = 111.0
    audit.snapshot("later")
    assert len(list(tmp_path.glob("*-key_events.json"))) == 2


def test_stall_calls_audit_snapshot():
    from src.motion.controller import MotionAborted, MotionController

    calls = []

    class Backend:
        audit = type("A", (), {"snapshot": staticmethod(calls.append)})()

    class Driver:
        active = {"right"}
        backend = Backend()

    ctl = MotionController.__new__(MotionController)
    ctl.driver = Driver()
    ctl.p = type("P", (), {"stall_s": 1.2, "stall_px": 6})()
    times = iter([0.0, 2.0])
    ctl.clock = lambda: next(times)
    ctl._stall = None
    pose = type("Pose", (), {"rope_id": None, "x": 10.0})()
    ctl._check_stall(pose)
    try:
        ctl._check_stall(pose)
    except MotionAborted as exc:
        assert calls == [str(exc)]
    else:
        raise AssertionError("expected stall")
