"""ESP32-S3 硬件键鼠：经串口把输入交给 firmware/maple_hid，由它以 USB HID 发给电脑。

帧格式见固件开头。连接在打开「允许控制」时才建立；连不上或中途断开都不回退到 SendInput，
否则用户会以为在用硬件。断开后固件的看门狗负责松开按键。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from src.input.hid_usage import usage
from src.input.input_driver import InputBlocked
from src.input.mouse import Win32Mouse

log = logging.getLogger(__name__)

FW_VERSION = 2     # 2：握手状态带报告发送失败计数
SYNC = 0xA5
FRAME_LEN = 7
CMD_KEY, CMD_ALL_UP, CMD_PING, CMD_MOVE, CMD_BUTTON, CMD_HEARTBEAT = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06
CMD_PONG = 0x83
MOUSE_LEFT = 0x01
ABS_MAX = 32767
STATUS_USB_MOUNTED = 0x01
STATUS_HOLDING = 0x02   # 固件自认为仍有键或鼠标按键按着
FAILS_SHIFT = 2         # 状态字节 bit2~7：USB 报告发送失败次数（6 位回绕，固件版本 2 起）
FAILS_MOD = 64

PING_EVERY = 10         # 每 10 次心跳握手一次，顺带发现 USB 口被拔
MAX_PING_MISSES = 3
READ_TIMEOUT_S = 0.1
HANDSHAKE_TIMEOUT_S = 0.3
WRITE_TIMEOUT_S = 0.2
KNOWN_USB_VIDS = {0x1A86, 0x10C4, 0x0403, 0x303A}   # CH34x、CP210x、FTDI、乐鑫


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
    watchdog: int = 0      # 固件上电以来看门狗松键次数（8 位回绕）
    fails: int = 0         # 固件上电以来 USB 报告发送失败次数（6 位回绕）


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
    ser.dtr = ser.rts = False       # 否则板子的自动复位电路可能重启芯片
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
        # 硬件键盘才有 Windows 自动重复，InputDriver 据此决定要不要开「松键避开自动重复」
        self.hardware_keyboard = True
        self.down: set[str] = set()        # 已发出按下、尚未发出松开的物理键名
        self.last_pong: tuple[Pong, float] | None = None
        self._fails: int | None = None     # 上一次握手里固件报告的 USB 发送失败次数
        self._lock = threading.Lock()
        self._ser = None
        self._stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self.connected_port = ""
        self.last_error = ""

    @classmethod
    def from_cfg(cls, cfg: dict) -> Esp32Hid:
        return cls(cfg.get("port", "auto"), cfg.get("baud", 921600),
                   float(cfg.get("heartbeat_ms", 100)) / 1000.0)

    @property
    def ready(self) -> bool:
        return self._ser is not None

    def status(self) -> dict:
        return {"backend": "esp32", "ready": self.ready, "port": self.connected_port,
                "error": self.last_error}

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
                problem = self._handshake(ser)
                if problem:
                    ser.close()
                    errors.append(f"{port} {problem}")
                    continue
                self._adopt(ser, port)
                return
            raise self._reject("；".join(errors))

    def _reject(self, message: str) -> InputBackendError:
        self.last_error = message
        log.error("ESP32 硬件输入不可用：%s", message)
        return InputBackendError(f"ESP32 硬件输入不可用：{message}")

    @staticmethod
    def _handshake(ser) -> str:
        """返回问题描述；空串表示可用。"""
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
            return f"握手失败：{exc}"
        finally:
            ser.timeout = previous_timeout
        if pong is None:
            return "没有回应，可能不是 MapleTool 固件"
        if pong.version != FW_VERSION:
            return f"固件版本 {pong.version}，需要 {FW_VERSION}，请重新烧录"
        if not pong.usb_mounted:
            return "USB 口未连接电脑，键盘不可用"
        return ""

    def _adopt(self, ser, port: str) -> None:
        self._ser, self.connected_port, self.last_error = ser, port, ""
        self._stop = threading.Event()
        self._monitor_thread = threading.Thread(target=self._monitor, args=(ser, self._stop),
                                                daemon=True, name="Esp32Hid")
        self._monitor_thread.start()
        log.warning("ESP32 硬件输入已连接：%s", port)

    def _monitor(self, ser, stop: threading.Event) -> None:
        tick = nonce = misses = 0
        while not stop.wait(self.heartbeat_s):
            tick += 1
            try:
                if tick % PING_EVERY:
                    self._write(ser, frame(CMD_HEARTBEAT))
                    continue
                nonce = (nonce + 1) & 0xFF
                self._write(ser, frame(CMD_PING, nonce))
                pong = parse_pong(ser.read(FRAME_LEN))
            except OSError as exc:
                self._fail(ser, f"串口断开：{exc}")
                return
            if pong is None or pong.nonce != nonce:
                misses += 1
                if misses >= MAX_PING_MISSES:
                    self._fail(ser, "固件没有回应")
                    return
                try:
                    ser.reset_input_buffer()
                except OSError as exc:
                    self._fail(ser, f"串口断开：{exc}")
                    return
                continue
            misses = 0
            if not pong.usb_mounted:
                self._fail(ser, "USB 口与电脑断开")
                return
            self.last_pong = (pong, time.monotonic())
            self._check_fails(pong)

    def _check_fails(self, pong: Pong) -> None:
        """固件版本 2 起握手带 USB 报告发送失败次数（6 位回绕）；增加了就告警（这期间的按键可能没送到电脑）。"""
        new = 0 if self._fails is None else (pong.fails - self._fails) % FAILS_MOD
        self._fails = pong.fails
        if new:
            log.warning("ESP32 固件 USB 报告发送失败 %d 次（上电以来累计 %d 次，64 回绕）：这期间的按键可能没送到电脑",
                        new, pong.fails)

    def _write(self, ser, data: bytes) -> None:
        with self._lock:
            if ser is self._ser:
                ser.write(data)

    def _fail(self, ser, reason: str) -> None:
        with self._lock:
            if ser is not self._ser:
                return
            self._ser, self.last_error = None, reason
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
        if down:
            self.down.add(name)
        else:
            self.down.discard(name)

    def move(self, x: int, y: int) -> None:
        """绝对坐标 0~32767。"""
        self._send(frame(CMD_MOVE, x & 0xFF, x >> 8, y & 0xFF, y >> 8), required=True)

    def button(self, mask: int, down: bool) -> None:
        self._send(frame(CMD_BUTTON, mask, 1 if down else 0), required=down)

    def _send(self, data: bytes, required: bool) -> None:
        """required=False 用于松开类指令：失败不算错误，固件看门狗已负责松开。"""
        ser = self._ser
        if ser is None:
            if required:
                raise InputBlocked(f"ESP32 未连接：{self.last_error}")
            return
        try:
            self._write(ser, data)
        except OSError as exc:
            self._fail(ser, f"串口断开：{exc}")
            if required:
                raise InputBlocked(f"ESP32 已断开：{exc}") from exc

    def mouse_backend(self, **kwargs) -> Esp32Mouse:
        return Esp32Mouse(self, **kwargs)

    def release_all(self) -> None:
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


class Esp32Mouse(Win32Mouse):
    """移动和点击走硬件；坐标换算和读键状态仍用 Win32，它们不产生输入。"""

    def __init__(self, device: Esp32Hid, screen_size: tuple[int, int] | None = None,
                 client_origin=None, store: Path | None = None):
        """双机模式：ESP32 插在 PC2，绝对坐标按 PC2 屏幕（screen_size）换算；
        client_origin() 给出客户区在 PC2 屏幕上的左上角（找不到时 None）。PC2 的光标读不到，
        cursor() 返回本工具上一次发出的绝对坐标（PC2 鼠标平时只有 ESP32 在动）。
        store：把上一次发出的坐标存到这个文件，下次启动读回来（11-25：每次重启后第一局测谎
        不知道光标在哪，鼠标直接跳到目标上）；屏幕尺寸变了就不用旧坐标。"""
        super().__init__()
        self.device = device
        self.screen_size = tuple(screen_size) if screen_size else None
        self.client_origin = client_origin
        self.store = Path(store) if store else None
        self._saved: tuple[int, int] | None = None
        self._saved_at = -1e9
        self.last_sent: tuple[int, int] | None = self._load()

    def _screen(self) -> tuple[int, int]:
        if self.screen_size:
            return self.screen_size
        return self.u32.GetSystemMetrics(0), self.u32.GetSystemMetrics(1)

    def _load(self) -> tuple[int, int] | None:
        if self.store is None:
            return None
        try:
            data = json.loads(self.store.read_text(encoding="utf-8"))
            if [int(v) for v in data["screen"]] != [int(v) for v in self._screen()]:
                log.info("鼠标位置记录的屏幕尺寸 %s 与现在 %s 不同，不用", data["screen"], list(self._screen()))
                return None
            point = (int(data["point"][0]), int(data["point"][1]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            log.warning("鼠标位置记录读取失败：%s", self.store, exc_info=True)
            return None
        self._saved = point
        log.info("读回上次的鼠标位置 %s", point)
        return point

    def flush(self) -> None:
        """把上一次发出的坐标写盘（移动中最多每秒一次；一段移动结束、测谎结束时调用）。"""
        point = self.last_sent
        if self.store is None or point is None or point == self._saved:
            return
        try:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.with_suffix(".tmp")
            tmp.write_text(json.dumps({"point": list(point), "screen": list(self._screen()),
                                       "saved_at": round(time.time(), 1)}), encoding="utf-8")
            os.replace(tmp, self.store)
            self._saved = point
        except OSError:
            log.warning("鼠标位置记录写入失败：%s", self.store, exc_info=True)

    def client_to_screen(self, hwnd: int, x: int, y: int) -> tuple[int, int] | None:
        if self.client_origin is None:
            return super().client_to_screen(hwnd, x, y)
        origin = self.client_origin()
        if origin is None:
            return None
        return origin[0] + x, origin[1] + y

    def cursor(self):
        # 双机时 PC1 的光标与 PC2 无关。ESP32 是绝对定位，上一次发出的点就是 PC2 光标现在的位置
        # （除非有人动过 PC2 的鼠标）；测谎平滑器靠它从光标处滑入目标，读不到时会直接跳到目标上
        # （11-25 双机首局测谎开局就是直接跳过去的）。本次启动还没发过坐标时返回 None。
        if self.client_origin is not None:
            return self.last_sent
        return super().cursor()

    def move(self, sx: int, sy: int) -> None:
        width, height = self._screen()
        self.device.move(min(ABS_MAX, max(0, round(sx * ABS_MAX / (width - 1)))),
                         min(ABS_MAX, max(0, round(sy * ABS_MAX / (height - 1)))))
        self.last_sent = (min(width - 1, max(0, int(sx))), min(height - 1, max(0, int(sy))))
        if self.store is not None and time.monotonic() - self._saved_at >= 1.0:
            self._saved_at = time.monotonic()
            self.flush()

    def click(self, sx: int, sy: int) -> None:
        self.move(sx, sy)
        time.sleep(0.03)
        self.device.button(MOUSE_LEFT, True)
        time.sleep(0.05)
        self.device.button(MOUSE_LEFT, False)
