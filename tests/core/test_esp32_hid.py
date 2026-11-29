import threading
import time

import pytest

from src.input.esp32_hid import (CMD_ALL_UP, CMD_BUTTON, CMD_KEY, CMD_MOVE, CMD_PING, FW_VERSION, Esp32Hid,
                                 InputBackendError, frame, parse_pong)
from src.input.esp32_mouse import Esp32Mouse
from src.input.hid_usage import usage
from src.input.input_driver import InputBlocked, InputDriver
from src.input.scancodes import _BASE, _EXTENDED, ALIASES


class FakeSerial:
    """模拟固件：回应握手，记录其余帧。"""

    def __init__(self, version=FW_VERSION, usb=True, answer=True):
        self.version, self.usb, self.answer = version, usb, answer
        self.timeout = 0.05
        self.frames, self.replies = [], []
        self.broken = self.closed = False
        self._lock = threading.Lock()

    def reset_input_buffer(self):
        with self._lock:
            self.replies.clear()

    def write(self, data):
        if self.broken:
            raise OSError("unplugged")
        cmd, nonce = data[1], data[2]
        with self._lock:
            self.frames.append(bytes(data))
            if cmd == CMD_PING and self.answer:
                body = bytes((0x83, self.version, nonce, 1 if self.usb else 0, 0))
                checksum = 0
                for value in body:
                    checksum ^= value
                self.replies.append(bytes((0xA5, *body, checksum)))

    def read(self, _size):
        if self.broken:
            raise OSError("unplugged")
        with self._lock:
            if self.replies:
                return self.replies.pop(0)
        time.sleep(0.001)
        return b""

    def close(self):
        self.closed = True

    def sent(self, cmd):
        with self._lock:
            return [f for f in self.frames if f[1] == cmd]


def hid(ser, **kwargs):
    return Esp32Hid(open_serial=lambda port, baud: ser, candidate_ports=lambda: ["COM9"],
                    heartbeat_s=0.005, **kwargs)


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_every_scancode_key_has_a_hid_usage():
    for name in (*_BASE, *_EXTENDED, *ALIASES):
        assert usage(name) > 0


def test_usage_matches_hid_table():
    assert (usage("A"), usage("1"), usage("0"), usage("F12")) == (0x04, 0x1E, 0x27, 0x45)
    assert (usage("LEFT"), usage("UP"), usage("SPACE"), usage("ALT")) == (0x50, 0x52, 0x2C, 0xE2)


def test_frame_round_trip_rejects_corruption():
    ser = FakeSerial()
    ser.write(frame(CMD_PING, 7))
    pong = ser.replies[0]
    assert parse_pong(pong).nonce == 7
    assert parse_pong(pong[:6] + bytes((pong[6] ^ 1,))) is None
    assert parse_pong(b"") is None


def test_handshake_then_key_frames():
    ser = FakeSerial()
    device = hid(ser)
    device.ensure_ready()
    assert device.ready and device.connected_port == "COM9"
    device.send("LEFT", True)
    device.send("LEFT", False)
    assert ser.sent(CMD_KEY) == [frame(CMD_KEY, 0x50, 1), frame(CMD_KEY, 0x50, 0)]
    device.close()
    assert ser.closed and not device.ready


@pytest.mark.parametrize("kwargs, message", [
    ({"answer": False}, "没有回应"),
    ({"version": 9}, "重新烧录"),
    ({"usb": False}, "USB 口"),
])
def test_rejects_unusable_device_without_connecting(kwargs, message):
    ser = FakeSerial(**kwargs)
    device = hid(ser)
    with pytest.raises(InputBackendError, match=message):
        device.ensure_ready()
    assert not device.ready and ser.closed and message in device.last_error


def test_no_ports_found_is_reported():
    device = Esp32Hid(open_serial=None, candidate_ports=lambda: [])
    with pytest.raises(InputBackendError, match="未找到"):
        device.ensure_ready()


def test_key_down_without_connection_is_blocked_key_up_is_not():
    device = hid(FakeSerial())
    with pytest.raises(InputBlocked):
        device.send("LEFT", True)
    device.send("LEFT", False)


def test_unplug_fails_once_and_blocks_keys():
    ser = FakeSerial()
    device = hid(ser)
    failures = []
    device.on_failure = failures.append
    device.ensure_ready()
    ser.broken = True
    assert wait_for(lambda: failures)
    assert not device.ready and len(failures) == 1 and "串口断开" in failures[0]
    with pytest.raises(InputBlocked):
        device.send("LEFT", True)


def test_usb_side_unplug_detected_by_ping():
    ser = FakeSerial()
    device = hid(ser)
    failures = []
    device.on_failure = failures.append
    device.ensure_ready()
    ser.usb = False
    assert wait_for(lambda: failures)
    assert "USB" in failures[0]


def test_silent_firmware_fails_after_missed_pings():
    ser = FakeSerial()
    device = hid(ser)
    failures = []
    device.on_failure = failures.append
    device.ensure_ready()
    ser.answer = False
    assert wait_for(lambda: failures, timeout=5)
    assert "没有回应" in failures[0]


def test_reconnects_after_failure():
    first, second = FakeSerial(), FakeSerial()
    ports = iter((first, second))
    device = Esp32Hid(open_serial=lambda port, baud: next(ports),
                      candidate_ports=lambda: ["COM9"], heartbeat_s=0.005)
    device.ensure_ready()
    first.broken = True
    assert wait_for(lambda: not device.ready)
    device.ensure_ready()
    assert device.ready and device.last_error == ""
    device.close()


def test_driver_release_all_uses_single_all_up_frame():
    ser = FakeSerial()
    device = hid(ser)
    device.ensure_ready()
    driver = InputDriver({"left": "LEFT", "jump": "ALT"}, device, gate=lambda: True)
    driver.key_down("left")
    ser.frames.clear()
    driver.release_all()
    assert ser.sent(CMD_ALL_UP) == [frame(CMD_ALL_UP)]
    assert ser.sent(CMD_KEY) == [] and not driver.active
    device.close()


def test_core_refuses_control_and_stops_on_failure(tmp_path):
    from src.common.config import load_config
    from src.core import ConsoleCore

    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["window"]["title"] = "__no_such_window__"
    ser = FakeSerial(usb=False)
    core = ConsoleCore(cfg, input_backend=hid(ser))
    try:
        with pytest.raises(InputBackendError):
            core.set_allowed(True)
        assert not core.allowed
        ser.usb = True
        core.set_allowed(True)
        assert core.allowed and core.status()["input"]["device"]["ready"]
        ser.broken = True
        assert wait_for(lambda: not core.allowed)
        assert not core._input_ready()
    finally:
        core.shutdown()


class FakeMouse(Esp32Mouse):
    def _screen(self):
        return 2560, 1440


def moves(ser):
    return [(f[2] | f[3] << 8, f[4] | f[5] << 8) for f in ser.sent(CMD_MOVE)]


def connected(version=2):
    """默认模拟固件 2（绝对坐标鼠标）；固件 3 的相对坐标见文件末尾。"""
    ser = FakeSerial(version=version)
    device = hid(ser)
    device.ensure_ready()
    return ser, device


def test_mouse_move_maps_to_hid_range():
    ser, device = connected()
    mouse = FakeMouse(device)
    mouse.move(0, 0)
    mouse.move(2559, 1439)
    assert moves(ser) == [(0, 0), (32767, 32767)]
    device.close()


def test_mouse_move_clamps_offscreen_targets():
    ser, device = connected()
    FakeMouse(device).move(99999, -5)
    assert moves(ser) == [(32767, 0)]
    device.close()


def test_mouse_move_sends_one_frame_without_correction():
    ser, device = connected()
    FakeMouse(device).move(1000, 500)
    assert len(moves(ser)) == 1
    device.close()


def test_mouse_click_presses_and_releases_left():
    ser, device = connected()
    FakeMouse(device).click(100, 100)
    assert ser.sent(CMD_BUTTON) == [frame(CMD_BUTTON, 1, 1), frame(CMD_BUTTON, 1, 0)]
    device.close()


def test_mouse_blocked_when_disconnected():
    device = hid(FakeSerial())
    with pytest.raises(InputBlocked):
        device.move(1, 1)
    device.button(1, False)


def test_core_uses_hardware_mouse_only_with_esp32(tmp_path):
    from types import SimpleNamespace

    from src.common.config import load_config
    from src.core import ConsoleCore
    from src.input.mouse import Win32Mouse

    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path / "hw")
    cfg["window"]["title"] = "__no_such_window__"
    core = ConsoleCore(cfg, input_backend=hid(FakeSerial()))
    try:
        assert isinstance(core.mouse.backend, Esp32Mouse)
    finally:
        core.shutdown()
    cfg["runtime"]["dir"] = str(tmp_path / "soft")
    core = ConsoleCore(cfg, input_backend=SimpleNamespace(send=lambda key, down: None))
    try:
        assert type(core.mouse.backend) is Win32Mouse
    finally:
        core.shutdown()


def test_firmware_usb_identity_matches_host_config():
    """11-25：固件换了 VID/PID，上位机靠 input.esp32.usb_id 在 Raw Input 里认 ESP32 键盘，两边要一致。"""
    import re
    import yaml
    from src.common.config import ROOT
    from src.input.raw_keyboard import ESP32_VID
    header = (ROOT / "firmware/maple_hid/usb_identity.h").read_text(encoding="utf-8")
    vid = int(re.search(r"MAPLE_USB_VID\s+0x([0-9A-Fa-f]{4})", header).group(1), 16)
    pid = int(re.search(r"MAPLE_USB_PID\s+0x([0-9A-Fa-f]{4})", header).group(1), 16)
    expected = f"VID_{vid:04X}&PID_{pid:04X}"
    cfg = yaml.safe_load((ROOT / "config/default.yaml").read_text(encoding="utf-8"))
    assert cfg["input"]["esp32"]["usb_id"] == expected == ESP32_VID
    assert "Espressif" not in header.split("#pragma once")[1] and "ESP32" not in header.split("#pragma once")[1]


# ---- 固件 3：相对坐标鼠标（11-26）----

def rel_moves(ser):
    def s16(lo, hi):
        v = lo | hi << 8
        return v - 0x10000 if v & 0x8000 else v
    from src.input.esp32_hid import CMD_MOVE_REL
    return [(s16(f[2], f[3]), s16(f[4], f[5])) for f in ser.sent(CMD_MOVE_REL)]


def test_firmware_2_and_3_both_accepted_and_mode_follows_version():
    ser2, dev2 = connected(2)
    ser3, dev3 = connected(3)
    assert not dev2.relative and dev3.relative
    dev2.close()
    dev3.close()
    dev4 = hid(FakeSerial(version=4))
    with pytest.raises(InputBackendError, match="固件版本 4"):
        dev4.ensure_ready()


def test_move_rel_frames_signed_16_bit():
    ser, device = connected(3)
    device.move_rel(-5, 300)
    device.move_rel(40000, 0)                     # 超出 16 位：拆成两帧
    assert rel_moves(ser) == [(-5, 300), (32767, 0), (7233, 0)]
    device.close()


def test_dual_pc_relative_mouse_sends_difference_from_recorded_position():
    ser, device = connected(3)
    mouse = Esp32Mouse(device, screen_size=(1920, 1080), client_origin=lambda: (277, 167))
    mouse.last_sent = (700, 400)
    mouse.move(760, 380)
    mouse.move(760, 380)                          # 没变：不发
    mouse.move(99999, -5)                         # 夹到屏幕内
    assert rel_moves(ser) == [(60, -20), (1159, -380)]
    assert mouse.cursor() == (1919, 0)
    assert ser.sent(CMD_MOVE) == []               # 不再发绝对坐标
    device.close()


def test_unknown_position_is_located_in_capture_or_not_moved():
    ser, device = connected(3)
    looked = []
    mouse = Esp32Mouse(device, screen_size=(1920, 1080), client_origin=lambda: (0, 0),
                       locate=lambda near: looked.append(near) or None)
    mouse.move(500, 500)
    assert rel_moves(ser) == [] and mouse.cursor() is None and looked == [None]
    mouse.locate = lambda near: (480, 520)
    mouse.move(500, 500)
    assert rel_moves(ser) == [(20, -20)] and mouse.cursor() == (500, 500)
    mouse.resync((510, 505))
    mouse.move(500, 500)
    assert rel_moves(ser)[-1] == (-10, -5)
    device.close()
