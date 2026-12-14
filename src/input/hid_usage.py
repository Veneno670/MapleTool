"""物理键名 → USB HID 键盘 Usage ID（Usage Page 0x07）。"""

from __future__ import annotations

ALIASES = {
    "CONTROL": "CTRL", "LCTRL": "CTRL", "LALT": "ALT", "LSHIFT": "SHIFT",
    "ESCAPE": "ESC", "RETURN": "ENTER", "PGUP": "PAGEUP", "PGDN": "PAGEDOWN",
    "DEL": "DELETE", "INS": "INSERT",
}

_USAGE = {
    **{chr(ord("A") + i): 0x04 + i for i in range(26)},
    **{str(i): 0x1D + i for i in range(1, 10)},
    "0": 0x27,
    "ENTER": 0x28, "ESC": 0x29, "BACKSPACE": 0x2A, "TAB": 0x2B, "SPACE": 0x2C,
    "MINUS": 0x2D, "EQUALS": 0x2E, "LBRACKET": 0x2F, "RBRACKET": 0x30, "BACKSLASH": 0x31,
    "SEMICOLON": 0x33, "QUOTE": 0x34, "BACKQUOTE": 0x35, "COMMA": 0x36, "PERIOD": 0x37,
    "SLASH": 0x38, "CAPSLOCK": 0x39,
    **{f"F{i}": 0x39 + i for i in range(1, 13)},
    "INSERT": 0x49, "HOME": 0x4A, "PAGEUP": 0x4B, "DELETE": 0x4C, "END": 0x4D,
    "PAGEDOWN": 0x4E, "RIGHT": 0x4F, "LEFT": 0x50, "DOWN": 0x51, "UP": 0x52,
    "CTRL": 0xE0, "SHIFT": 0xE1, "ALT": 0xE2, "RCTRL": 0xE4, "RSHIFT": 0xE5, "RALT": 0xE6,
}


USAGES = _USAGE


def usage(name: str) -> int:
    key = str(name).strip().upper()
    key = ALIASES.get(key, key)
    if key in _USAGE:
        return _USAGE[key]
    raise KeyError(f"不支持的按键: {name}")
