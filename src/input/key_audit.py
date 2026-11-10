"""按键状态核对（只记录，不纠正）：查 11-07 ESP32 卡方向键到底卡在哪一层。

同时看三处状态：
- 程序：Esp32Hid.down，已发出按下、尚未发出松开的键；
- 固件：握手回应里的「仍有键按着」位（每秒一次，或按需提前）；
- Windows：Raw Input 收到的、来自 ESP32 键盘（VID 303A）的按下/松开。

判读：固件说按着而程序已松开 → 松开帧没被固件处理；固件已松开但 Windows 仍按着 → USB/驱动；
三处都已松开、人物却还在往一边走 → 游戏漏了松开。

11-08 起还保留 Raw Input 原始事件流（含自动重复、NumLock 假 Shift、SendInput 注入），移动卡住时
连同程序自己的按下/松开导出到 .runtime/key_events/，用来比对硬件与 SendInput 输入到底差在哪。
"""

from __future__ import annotations

import ctypes
import json
import logging
import threading
import time
from collections import deque
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from src.input.esp32_hid import FAILS_MOD
from src.input.scancodes import _BASE, _EXTENDED, ALIASES

log = logging.getLogger(__name__)

ESP32_VID = "VID_303A"
_NAMES = {**{(code, False): name for name, code in _BASE.items()},
          **{(code, True): name for name, code in _EXTENDED.items()}}


def canonical(name: str) -> str:
    key = str(name).strip().upper()
    return ALIASES.get(key, key)


def key_name(make_code: int, e0: bool) -> str:
    return _NAMES.get((make_code, e0), f"SC{make_code:02X}{'E0' if e0 else ''}")


class RawKeyboardMonitor:
    """后台线程注册 Raw Input（RIDEV_INPUTSINK），游戏在前台时也能收到；按设备记录当前按着的键。"""

    WM_INPUT, WM_QUIT = 0x00FF, 0x0012
    RIM_TYPEKEYBOARD, RID_INPUT, RIDI_DEVICENAME = 1, 0x10000003, 0x20000007
    RIDEV_INPUTSINK, RIDEV_REMOVE = 0x00000100, 0x00000001
    RI_KEY_BREAK, RI_KEY_E0 = 0x01, 0x02

    def __init__(self, vid: str = ESP32_VID):
        self.vid = vid.upper()
        self._lock = threading.Lock()
        self._down: dict[int, set[str]] = {}
        self._names: dict[int, str] = {}
        self.events: deque[dict] = deque(maxlen=6000)   # 30 次/秒自动重复下约够 1 分钟以上
        self._last_repeat: dict[str, float] = {}         # ESP32 键盘：每个键最近一次 Windows 自动重复的时刻
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self.error = ""

    @classmethod
    def start_or_none(cls) -> RawKeyboardMonitor | None:
        monitor = cls()
        try:
            monitor.start()
        except OSError as exc:
            log.warning("按键核对：Raw Input 不可用，只核对程序与固件：%s", exc)
            return None
        return monitor

    # ---- 状态 ----
    def source(self, device: int) -> str:
        if not device:
            return "injected"                         # SendInput 注入（含本程序 sendinput 模式）
        return "esp32" if self.vid in self._device_name(device).upper() else "other"

    def on_key(self, device: int, make_code: int, flags: int, vkey: int = 0, message: int = 0,
               extra: int = 0, t: float | None = None) -> None:
        t = time.perf_counter() if t is None else t
        name = key_name(make_code, bool(flags & self.RI_KEY_E0))
        down = not flags & self.RI_KEY_BREAK
        src = self.source(device)
        if device and device not in self._down:
            log.info("按键核对：Raw Input 首次收到键盘设备按键（%s）：%s",
                     "ESP32" if src == "esp32" else "其他键盘", self._device_name(device) or device)
        with self._lock:
            keys = self._down.setdefault(device, set())
            repeat = down and name in keys            # 已按着又来按下 = Windows 自动重复
            # 原始事件全部留存（含注入、假 Shift、自动重复），卡住时导出
            self.events.append({"t": t, "src": src, "dev": int(device or 0), "key": name,
                                "make": make_code, "flags": flags, "vk": vkey, "msg": message,
                                "extra": extra, "down": down, "repeat": repeat})
            if make_code in (0, 0xFF):      # 注入的也记状态（设备 0），才能认出模拟的自动重复
                return
            if src == "esp32":
                if repeat:
                    self._last_repeat[name] = t
                elif not down:
                    self._last_repeat.pop(name, None)
            if down:
                keys.add(name)
            else:
                keys.discard(name)

    def last_repeat(self, name: str) -> float | None:
        """ESP32 键盘上这个键最近一次自动重复的时刻（perf_counter）；没在重复时为 None。"""
        with self._lock:
            return self._last_repeat.get(canonical(name))

    def recent(self, since: float) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self.events if e["t"] >= since]

    def device_down(self) -> set[str]:
        """来自 ESP32 键盘、Windows 认为仍按着的键。"""
        with self._lock:
            items = [(dev, set(keys)) for dev, keys in self._down.items()]
        result: set[str] = set()
        for dev, keys in items:
            if self.vid in self._device_name(dev).upper():
                result |= keys
        return result

    def _device_name(self, device: int) -> str:
        if device not in self._names:
            self._names[device] = self._query_name(device)
        return self._names[device]

    def _query_name(self, device: int) -> str:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        size = wintypes.UINT(0)
        u32.GetRawInputDeviceInfoW(wintypes.HANDLE(device), self.RIDI_DEVICENAME, None, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_unicode_buffer(size.value + 1)
        if u32.GetRawInputDeviceInfoW(wintypes.HANDLE(device), self.RIDI_DEVICENAME, buf,
                                      ctypes.byref(size)) in (0, 0xFFFFFFFF):
            return ""
        return buf.value

    # ---- 线程 ----
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="RawKeyboard")
        self._thread.start()
        self._ready.wait(2)
        if self.error:
            raise OSError(self.error)

    def stop(self) -> None:
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                        ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]

        class RAWINPUTHEADER(ctypes.Structure):
            _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                        ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]

        class RAWKEYBOARD(ctypes.Structure):
            _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT),
                        ("Reserved", wintypes.USHORT), ("VKey", wintypes.USHORT),
                        ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]

        class RAWINPUT(ctypes.Structure):
            _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]

        u32.DefWindowProcW.restype = LRESULT
        u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                        ctypes.POINTER(wintypes.UINT), wintypes.UINT]
        u32.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                               ctypes.POINTER(wintypes.UINT)]
        u32.GetRawInputDeviceInfoW.restype = wintypes.UINT
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        u32.RegisterClassW.restype = wintypes.ATOM
        u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = LRESULT
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        header_size = ctypes.sizeof(RAWINPUTHEADER)

        def proc(hwnd, msg, wparam, lparam):
            if msg == self.WM_INPUT:
                data = RAWINPUT()
                size = wintypes.UINT(ctypes.sizeof(data))
                got = u32.GetRawInputData(wintypes.HANDLE(lparam), self.RID_INPUT, ctypes.byref(data),
                                          ctypes.byref(size), header_size)
                if got not in (0, 0xFFFFFFFF) and data.header.dwType == self.RIM_TYPEKEYBOARD:
                    kb = data.keyboard
                    self.on_key(data.header.hDevice or 0, kb.MakeCode, kb.Flags, kb.VKey, kb.Message,
                                kb.ExtraInformation)
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = WNDPROC(proc)          # 保持引用，防止被回收
        try:
            instance = k32.GetModuleHandleW(None)
            cls_name = f"MapleToolRawKeyboard{id(self)}"
            wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=instance, lpszClassName=cls_name)
            if not u32.RegisterClassW(ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())
            hwnd = u32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0,
                                       wintypes.HWND(-3), None, instance, None)   # HWND_MESSAGE
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            dev = RAWINPUTDEVICE(0x01, 0x06, self.RIDEV_INPUTSINK, hwnd)
            if not u32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
                raise ctypes.WinError(ctypes.get_last_error())
        except OSError as exc:
            self.error = str(exc)
            self._ready.set()
            return
        self._thread_id = k32.GetCurrentThreadId()
        self._ready.set()
        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        u32.RegisterRawInputDevices(ctypes.byref(RAWINPUTDEVICE(0x01, 0x06, self.RIDEV_REMOVE, None)),
                                    1, ctypes.sizeof(RAWINPUTDEVICE))
        u32.DestroyWindow(hwnd)


def keyboard_settings() -> dict:
    """只读：NumLock（开着时 Windows 会给硬件方向键包上假 Shift）与键盘自动重复设置。"""
    try:
        u32 = ctypes.windll.user32
        delay, speed = wintypes.UINT(), wintypes.UINT()
        u32.SystemParametersInfoW(0x0016, 0, ctypes.byref(delay), 0)    # SPI_GETKEYBOARDDELAY
        u32.SystemParametersInfoW(0x000A, 0, ctypes.byref(speed), 0)    # SPI_GETKEYBOARDSPEED
        return {"numlock": bool(u32.GetKeyState(0x90) & 1),
                "repeat_delay_ms": 250 * (delay.value + 1), "repeat_speed_index": speed.value}
    except (AttributeError, OSError):
        return {}


def repeat_timing() -> tuple[float, float]:
    """Windows 键盘自动重复的（延迟秒, 间隔秒）。速度档 0~31 约对应每秒 2.5~30 次。"""
    s = keyboard_settings()
    delay = s.get("repeat_delay_ms", 500) / 1000.0
    rate = 2.5 + s.get("repeat_speed_index", 31) * 27.5 / 31
    return delay, 1.0 / rate


def summarize(events: list[dict], src: str = "esp32") -> str:
    """原始事件按键汇总（esp32 或 injected）：按下/自动重复/松开次数，假 Shift 单列。"""
    stats: dict[str, list[int]] = {}
    for e in events:
        if e["src"] != src:
            continue
        s = stats.setdefault(e["key"], [0, 0, 0])
        s[1 if e["repeat"] else 0 if e["down"] else 2] += 1
    if not stats:
        return "无 ESP32 事件" if src == "esp32" else "无 SendInput 事件"
    return "，".join(f"{k} 按{v[0]}/重复{v[1]}/松{v[2]}" for k, v in sorted(stats.items()))


def _fmt(keys) -> str:
    return "[" + ", ".join(sorted(keys)) + "]" if keys else "[]"


class KeyAudit:
    """每次握手核对三处状态；同样的不一致连续出现 ``confirm`` 次才告警，恢复一致时再记一条。"""

    def __init__(self, device, raw: RawKeyboardMonitor | None = None, confirm: int = 2,
                 clock=time.monotonic, dump_dir: Path | None = None, window_s: float = 15.0,
                 keep: int = 300, perf=time.perf_counter):
        self.device, self.raw, self.confirm, self.clock = device, raw, int(confirm), clock
        self.dump_dir = Path(dump_dir) if dump_dir else None
        self.window_s, self.keep, self.perf = float(window_s), int(keep), perf
        self._program: deque[dict] = deque(maxlen=3000)   # 程序自己发出的按下/松开
        self._last_dump: float | None = None
        self._last: tuple[str, ...] = ()
        self._streak = 0
        self._reported: tuple[tuple[str, ...], float] | None = None
        self._pending: list[str] = []
        self._fails: int | None = None   # 上一次握手里固件报告的发送失败次数
        self._lock = threading.Lock()
        device.on_pong = self.on_pong
        device.audit = self

    def windows_down(self) -> set[str] | None:
        return self.raw.device_down() if self.raw else None

    def problems(self, pong) -> tuple[str, ...]:
        host = {canonical(k) for k in self.device.down}
        found = []
        if pong.holding and not host:
            found.append("固件仍有键按着，程序已全部松开")
        if host and not pong.holding:
            found.append(f"程序按着 {_fmt(host)}，固件却没有按着的键")
        win = self.windows_down()
        if win is not None:
            if win - host:
                found.append(f"Windows 仍收到 ESP32 按着 {_fmt(win - host)}，程序已松开")
            if host - win:
                found.append(f"程序按着 {_fmt(host - win)}，Windows 没收到")
        return tuple(found)

    @property
    def hardware(self) -> bool:
        return hasattr(self.device, "ping_soon")

    def describe(self, pong, age: float | None) -> str:
        host = _fmt({canonical(k) for k in self.device.down})
        if not self.hardware:
            gap = getattr(self.device, "gap_s", 0) * 1000
            rep = getattr(self.device, "repeat", None)
            extra = (f"，模拟自动重复 {rep[0] * 1000:.0f}ms/{rep[1] * 1000:.1f}ms，已补发 {self.device.repeats} 次"
                     if rep else "")
            return f"程序按着 {host}；输入方式 SendInput（相邻按键间隔 {gap:.1f}ms{extra}）"
        if pong is None:
            fw = "未知（还没有握手回应）"
        else:
            fw = (f"{'有键按着' if pong.holding else '无按键'}（{age:.2f}s 前，看门狗累计 {pong.watchdog} 次，"
                  f"报告发送失败累计 {getattr(pong, 'fails', 0)} 次）"
                  if age is not None else f"{'有键按着' if pong.holding else '无按键'}")
        win = self.windows_down()
        return f"程序按着 {host}；固件 {fw}；Windows 从 ESP32 收到按着 {'未监听' if win is None else _fmt(win)}"

    def on_pong(self, pong) -> None:
        found = self.problems(pong)
        now = self.clock()
        with self._lock:
            pending, self._pending = self._pending, []
            self._streak = self._streak + 1 if found == self._last else 1
            self._last = found
            fails = getattr(pong, "fails", 0)
            new_fails = 0 if self._fails is None else (fails - self._fails) % FAILS_MOD
            self._fails = fails
            report = None
            if found and self._streak == self.confirm and (self._reported is None or self._reported[0] != found):
                self._reported = (found, now)
                report = "warn"
            elif not found and self._reported is not None:
                report = ("clear", now - self._reported[1])
                self._reported = None
        if new_fails:
            reason = f"固件 USB 报告发送失败 {new_fails} 次"
            log.warning("%s（上电以来累计 %d 次，64 回绕）：这期间的按键可能没送到电脑。%s",
                        reason, fails, self.describe(pong, 0.0))
            try:
                self._dump(reason)
            except OSError:
                log.exception("按键事件导出失败")
        for reason in pending:
            log.warning("按键快照（%s，最新握手）：%s", reason, self.describe(pong, 0.0))
        if report == "warn":
            log.warning("按键状态不一致：%s。%s", "；".join(found), self.describe(pong, 0.0))
        elif report:
            log.warning("按键状态恢复一致（持续约 %.1fs）：%s", report[1], self.describe(pong, 0.0))

    def snapshot(self, reason: str) -> None:
        """移动卡住时调用：先按上一次握手记一条，再要一次新握手、拿到后补记。"""
        last = getattr(self.device, "last_pong", None)
        pong, age = (last[0], self.clock() - last[1]) if last else (None, None)
        log.warning("按键快照（%s）：%s", reason, self.describe(pong, age))
        try:
            self._dump(reason)
        except OSError:
            log.exception("按键事件导出失败")
        with self._lock:
            self._pending.append(reason)
        ping_soon = getattr(self.device, "ping_soon", None)
        if ping_soon:
            ping_soon()

    def on_driver_key(self, key: str, down: bool, ts: float) -> None:
        """InputDriver 监听器：ts 为 perf_counter，与 Raw Input 事件同一时钟。"""
        self._program.append({"t": ts, "key": key, "down": down})

    def _dump(self, reason: str) -> Path | None:
        """导出卡住前 window_s 秒的程序按键与 Raw Input 原始事件；同一段卡住只导一次。"""
        if self.dump_dir is None:
            return None
        now = self.perf()
        if self._last_dump is not None and now - self._last_dump < self.window_s:
            return None
        self._last_dump = now
        since = now - self.window_s
        raw = self.raw.recent(since) if self.raw else []
        program = [dict(e) for e in list(self._program) if e["t"] >= since]
        for e in (*raw, *program):
            e["t"] = round(e["t"] - now, 4)               # 相对导出时刻的秒数（负数）
        doc = {"reason": reason, "saved_at": datetime.now().isoformat(timespec="milliseconds"),
               "window_s": self.window_s, "keyboard": keyboard_settings(),
               "input": "esp32" if self.hardware else "sendinput",
               "sendinput_gap_ms": round(getattr(self.device, "gap_s", 0) * 1000, 3),
               "sendinput_repeat": [round(v * 1000, 1) for v in getattr(self.device, "repeat", None) or ()] or None,
               "program_down": sorted(canonical(k) for k in self.device.down),
               "windows_down_esp32": sorted(self.windows_down() or []),
               "program": program, "raw": raw}
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        path = self.dump_dir / f"{datetime.now():%Y%m%d-%H%M%S-%f}-key_events.json"
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        for old in sorted(self.dump_dir.glob("*-key_events.json"))[:-self.keep]:
            old.unlink(missing_ok=True)
        log.warning("按键事件已导出（前 %.0fs，原始 %d 条，程序 %d 条；%s）：%s",
                    self.window_s, len(raw), len(program),
                    summarize(raw, "esp32" if self.hardware else "injected"), path)
        return path

    def close(self) -> None:
        if self.raw:
            self.raw.stop()
