"""Raw Input 键盘监视：只给「松方向键避开 Windows 自动重复」用（input.repeat_guard_ms，11-09）。

硬件键盘（ESP32，按 input.esp32.usb_id 认设备）按住超过约半秒，Windows 会每 29~45ms 补发一次「按下」（自动重复）。
11-09 三次真卡键都是松键刚好落在一次重复之后 0.2~4.4ms，游戏漏了松开。InputDriver 松方向键前用
``last_repeat`` 看一眼最近一次重复，避开那几毫秒。

11-07～11-14 查卡方向键时这里还有按键状态核对、原始事件导出和 SendInput 对照实验，卡键解决后已删（11-18）。
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes

from src.input.scancodes import _BASE, _EXTENDED, ALIASES

log = logging.getLogger(__name__)

# 固件 firmware/maple_hid/usb_identity.h 里的 VID/PID（11-25 起；之前是乐鑫默认的 VID_303A&PID_1001）
ESP32_VID = "VID_1209&PID_0001"
_NAMES = {**{(code, False): name for name, code in _BASE.items()},
          **{(code, True): name for name, code in _EXTENDED.items()}}


def canonical(name: str) -> str:
    key = str(name).strip().upper()
    return ALIASES.get(key, key)


def key_name(make_code: int, e0: bool) -> str:
    return _NAMES.get((make_code, e0), f"SC{make_code:02X}{'E0' if e0 else ''}")


class RawKeyboardMonitor:
    """后台线程注册 Raw Input（RIDEV_INPUTSINK），游戏在前台时也能收到；记下 ESP32 键盘每个键最近一次自动重复。"""

    WM_INPUT, WM_QUIT = 0x00FF, 0x0012
    RIM_TYPEKEYBOARD, RID_INPUT, RIDI_DEVICENAME = 1, 0x10000003, 0x20000007
    RIDEV_INPUTSINK, RIDEV_REMOVE = 0x00000100, 0x00000001
    RI_KEY_BREAK, RI_KEY_E0 = 0x01, 0x02

    def __init__(self, vid: str = ESP32_VID):
        self.vid = vid.upper()
        self._lock = threading.Lock()
        self._down: dict[int, set[str]] = {}
        self._names: dict[int, str] = {}
        self._last_repeat: dict[str, float] = {}
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self.error = ""

    @classmethod
    def start_or_none(cls, vid: str = ESP32_VID) -> RawKeyboardMonitor | None:
        monitor = cls(vid)
        try:
            monitor.start()
        except OSError as exc:
            log.warning("Raw Input 不可用，松方向键不避开自动重复：%s", exc)
            return None
        return monitor

    def on_key(self, device: int, make_code: int, flags: int, t: float | None = None) -> None:
        if not device or make_code in (0, 0xFF):
            return                                     # SendInput 注入的、无扫描码的不管
        t = time.perf_counter() if t is None else t
        if self.vid not in self._device_name(device).upper():
            return
        name = key_name(make_code, bool(flags & self.RI_KEY_E0))
        down = not flags & self.RI_KEY_BREAK
        with self._lock:
            keys = self._down.setdefault(device, set())
            if down and name in keys:                  # 已按着又来按下 = Windows 自动重复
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
                    self.on_key(data.header.hDevice or 0, data.keyboard.MakeCode, data.keyboard.Flags)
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
