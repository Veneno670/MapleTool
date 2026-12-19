"""ESP32-S3 硬件键鼠（固件 4 专用）：经串口把按键与相对鼠标位移交给 firmware/maple_hid，由原生双接口 USB HID 发给 PC2。

连接在打开「允许控制」时建立；连不上或中途断开绝不回退软件输入，断开后固件看门狗自动释放全部按键。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from src.input.hid_usage import usage
from src.input.input_driver import InputBlocked

log = logging.getLogger(__name__)

FW_VERSION = 4
FW_SUPPORTED = (4,)
SYNC = 0xA5
FRAME_LEN = 7
CMD_KEY, CMD_ALL_UP, CMD_PING, CMD_BUTTON, CMD_HEARTBEAT = 0x01, 0x02, 0x03, 0x05, 0x06
CMD_MOVE_REL = 0x07
CMD_PONG = 0x83
MOUSE_LEFT = 0x01
STATUS_USB_MOUNTED = 0x01
STATUS_HOLDING = 0x02
FAILS_SHIFT = 2
FAILS_MOD = 64

PING_EVERY = 10
MAX_PING_MISSES = 3
READ_TIMEOUT_S = 0.1
HANDSHAKE_TIMEOUT_S = 0.3
WRITE_TIMEOUT_S = 0.2
KNOWN_USB_VIDS = {0x1A86, 0x10C4, 0x0403, 0x303A}


class InputBackendError(RuntimeError):
    """硬件输入不可用；信息直接显示给用户。"""


def frame(cmd: int, d0: int = 0, d1: int = 0, d2: int = 0, d3: int = 0) -> bytes:
    body = bytes((cmd, d0, d1, d2, d3))
    checksum = 0
    for value in body:
        checksum ^= value
    return bytes((SYNC, *body, checksum))


@dataclass(frozen=True)
class Pong:
    version: int
    nonce: int
    usb_mounted: bool
    holding: bool = False
    watchdog: int = 0
    fails: int = 0


def parse_pong(data: bytes) -> Pong | None:
    if len(data) != FRAME_LEN or data[0] != SYNC or data[1] != CMD_PONG:
        return None
    checksum = 0
    for value in data[1:6]:
        checksum ^= value
    if checksum != data[6]:
        return None
    return Pong(data[2], data[3], bool(data[4] & STATUS_USB_MOUNTED),
                bool(data[4] & STATUS_HOLDING), data[5], data[4] >> FAILS_SHIFT)


def _open_serial(port: str, baud: int):
    import serial
    ser = serial.Serial()
    ser.port, ser.baudrate = port, baud
    ser.timeout, ser.write_timeout = READ_TIMEOUT_S, WRITE_TIMEOUT_S
    ser.dtr = ser.rts = False
    ser.open()
    return ser


def _candidate_ports() -> list[str]:
    from serial.tools import list_ports
    return [p.device for p in list_ports.comports() if p.vid in KNOWN_USB_VIDS]


class Esp32Hid:
    def __init__(self, port: str = "auto", baud: int = 921600, heartbeat_s: float = 0.1,
                 open_serial=_open_serial, candidate_ports=_candidate_ports):
        self.port, self.baud, self.heartbeat_s = str(port), int(baud), float(heartbeat_s)
        self._open_serial, self._candidate_ports = open_serial, candidate_ports
        self.on_failure: Callable[[str], None] | None = None
        self.down: set[str] = set()
        self.last_pong: tuple[Pong, float] | None = None
        self._fails: int | None = None
        self._lock = threading.Lock()
        self._ser = None
        self._stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._last_tx_at = 0.0
        self.streaming_mouse = False    # 测谎 55Hz 连续发鼠标期间暂停串口同步 PING 读取，消除 CH343 读写锁竞争卡顿
        self.streaming_idle_mouse = False  # 平时/归位滑鼠期间暂停串口同步 PING 读取，避免锁竞争卡顿
        self.connected_port = ""
        self.last_error = ""
        self.fw_version: int | None = None

    @classmethod
    def from_cfg(cls, cfg: dict) -> Esp32Hid:
        return cls(cfg.get("port", "auto"), cfg.get("baud", 921600),
                   float(cfg.get("heartbeat_ms", 100)) / 1000.0)

    @property
    def ready(self) -> bool:
        return self._ser is not None

    @property
    def relative(self) -> bool:
        return True

    def status(self) -> dict:
        return {"backend": "esp32", "ready": self.ready, "port": self.connected_port,
                "fw_version": self.fw_version, "error": self.last_error}

    def ensure_ready(self) -> None:
        with self._lock:
            if self._ser is not None:
                return
            ports = [self.port] if self.port.lower() != "auto" else self._candidate_ports()
            if not ports:
                raise self._reject("未找到 ESP32 串口，请检查 COM 口的连接")
            errors = []
            for port in ports:
                try:
                    ser = self._open_serial(port, self.baud)
                except OSError as exc:
                    errors.append(f"{port} 打开失败：{exc}")
                    continue
                problem, pong = self._handshake(ser)
                if problem:
                    ser.close()
                    errors.append(f"{port} {problem}")
                    continue
                self.fw_version = pong.version
                self._adopt(ser, port)
                return
            raise self._reject("；".join(errors))

    def _reject(self, message: str) -> InputBackendError:
        self.last_error = message
        log.error("ESP32 硬件输入不可用：%s", message)
        return InputBackendError(f"ESP32 硬件输入不可用：{message}")

    @staticmethod
    def _handshake(ser) -> tuple[str, Pong | None]:
        pong = None
        previous_timeout = ser.timeout
        ser.timeout = HANDSHAKE_TIMEOUT_S
        try:
            for nonce in (0x5A, 0xC3):
                ser.reset_input_buffer()
                ser.write(frame(CMD_PING, nonce))
                pong = parse_pong(ser.read(FRAME_LEN))
                if pong and pong.nonce == nonce:
                    break
                pong = None
        except OSError as exc:
            return f"握手失败：{exc}", None
        finally:
            ser.timeout = previous_timeout
        if pong is None:
            return "没有回应，可能不是 MapleTool 固件", None
        if pong.version not in FW_SUPPORTED:
            return f"固件版本 {pong.version}，需要固件 {FW_VERSION}，请重新烧录", pong
        if not pong.usb_mounted:
            return "USB 口未连接 PC2，键鼠不可用", pong
        return "", pong

    def _adopt(self, ser, port: str) -> None:
        self._ser, self.connected_port, self.last_error = ser, port, ""
        self._last_tx_at = time.monotonic()
        self._stop = threading.Event()
        self._monitor_thread = threading.Thread(target=self._monitor, args=(ser, self._stop),
                                                daemon=True, name="Esp32Hid")
        self._monitor_thread.start()
        log.warning("ESP32 硬件输入已连接：%s（固件 %s，双接口相对鼠标）", port, self.fw_version)

    def _monitor(self, ser, stop: threading.Event) -> None:
        tick = nonce = misses = 0
        while not stop.wait(self.heartbeat_s):
            tick += 1
            now = time.monotonic()
            try:
                # 高频鼠标跟随或平时滑鼠期间不发同步 CMD_PING（避免 ser.read / reset_input_buffer 与写流争用 CH343 驱动锁）
                if self.streaming_mouse or self.streaming_idle_mouse or (tick % PING_EVERY):
                    if now - self._last_tx_at >= self.heartbeat_s * 0.6:
                        self._write(ser, frame(CMD_HEARTBEAT))
                    continue
                nonce = (nonce + 1) & 0xFF
                pong = self._ping_once(ser, nonce)
            except OSError as exc:
                self._fail(ser, f"串口断开：{exc}")
                return
            if pong is None or pong.nonce != nonce:
                misses += 1
                if misses >= MAX_PING_MISSES:
                    self._fail(ser, "固件没有回应")
                    return
                try:
                    with self._lock:
                        if ser is self._ser:
                            ser.reset_input_buffer()
                except OSError as exc:
                    self._fail(ser, f"串口断开：{exc}")
                    return
                continue
            misses = 0
            if not pong.usb_mounted:
                self._fail(ser, "USB 口与 PC2 断开")
                return
            self.last_pong = (pong, time.monotonic())
            self._check_fails(pong)

    def _ping_once(self, ser, nonce: int) -> Pong | None:
        with self._lock:
            if ser is not self._ser:
                return None
            ser.write(frame(CMD_PING, nonce))
            self._last_tx_at = time.monotonic()
            return parse_pong(ser.read(FRAME_LEN))

    def _check_fails(self, pong: Pong) -> None:
        new = 0 if self._fails is None else (pong.fails - self._fails) % FAILS_MOD
        self._fails = pong.fails
        if new:
            log.warning("ESP32 固件 USB 报告发送失败 %d 次（累计 %d 次，64 回绕）", new, pong.fails)

    def _write(self, ser, data: bytes) -> bool:
        with self._lock:
            if ser is self._ser:
                ser.write(data)
                self._last_tx_at = time.monotonic()
                return True
            return False

    def _fail(self, ser, reason: str) -> None:
        with self._lock:
            if ser is not self._ser:
                return
            self._ser, self.last_error = None, reason
            self.down.clear()
            self._stop.set()
            try:
                ser.close()
            except OSError:
                log.exception("关闭串口失败")
        log.error("ESP32 硬件输入失效：%s", reason)
        if self.on_failure:
            try:
                self.on_failure(reason)
            except Exception:
                log.exception("ESP32 失效回调失败")

    def send(self, physical: str, down: bool) -> None:
        self._send(frame(CMD_KEY, usage(physical), 1 if down else 0), required=down)
        name = str(physical).upper()
        with self._lock:
            if down:
                self.down.add(name)
            else:
                self.down.discard(name)

    def move_rel(self, dx: int, dy: int) -> None:
        """相对位移（固件 4 自适应无空洞 DDA 摊分送出）。"""
        while dx or dy:
            sx, sy = max(-32768, min(32767, dx)), max(-32768, min(32767, dy))
            ux, uy = sx & 0xFFFF, sy & 0xFFFF
            self._send(frame(CMD_MOVE_REL, ux & 0xFF, ux >> 8, uy & 0xFF, uy >> 8), required=True)
            dx, dy = dx - sx, dy - sy

    def button(self, mask: int, down: bool) -> None:
        self._send(frame(CMD_BUTTON, mask, 1 if down else 0), required=down)

    def _send(self, data: bytes, required: bool) -> None:
        ser = self._ser
        if ser is None:
            if required:
                raise InputBlocked(f"ESP32 未连接：{self.last_error}")
            return
        try:
            sent = self._write(ser, data)
        except OSError as exc:
            self._fail(ser, f"串口断开：{exc}")
            if required:
                raise InputBlocked(f"ESP32 已断开：{exc}") from exc
            return
        if not sent and required:
            raise InputBlocked(f"ESP32 已断开：{self.last_error}")

    def mouse_backend(self, **kwargs):
        from src.input.esp32_mouse import Esp32Mouse
        return Esp32Mouse(self, **kwargs)

    def release_all(self) -> None:
        with self._lock:
            self.down.clear()
        ser = self._ser
        if ser is None:
            return
        try:
            self._write(ser, frame(CMD_ALL_UP))
        except OSError as exc:
            self._fail(ser, f"串口断开：{exc}")

    def close(self) -> None:
        self.release_all()
        thread = self._monitor_thread
        self._stop.set()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)
        with self._lock:
            ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except OSError:
                log.exception("关闭串口失败")
