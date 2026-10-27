"""Foreground activation using an injected status reader; no HTTP or game input."""
import time
from src.ui.bridge_client import _activate


def focus_status(read_status, wait=2., activate=_activate, sleep=time.sleep, cancelled=lambda: False):
    try:
        window = read_status().get('window') or {}
        hwnd = window.get('hwnd')
        if type(hwnd) is not int or not hwnd or cancelled(): return False
        if window.get('foreground'): return True
        activate(hwnd, bool(window.get('minimized')))
        deadline = time.monotonic() + wait
        while not cancelled() and time.monotonic() < deadline:
            sleep(.1)
            if (read_status().get('window') or {}).get('foreground'): return True
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
        return False
    return False
