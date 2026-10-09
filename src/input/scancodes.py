"""物理键名 → (扫描码, 是否扩展键)。Set 1 扫描码；扩展键发送时需带 KEYEVENTF_EXTENDEDKEY。"""

from __future__ import annotations

_BASE = {
    "ESC": 0x01, "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07,
    "7": 0x08, "8": 0x09, "9": 0x0A, "0": 0x0B, "MINUS": 0x0C, "EQUALS": 0x0D,
    "BACKSPACE": 0x0E, "TAB": 0x0F,
    "Q": 0x10, "W": 0x11, "E": 0x12, "R": 0x13, "T": 0x14, "Y": 0x15, "U": 0x16,
    "I": 0x17, "O": 0x18, "P": 0x19, "LBRACKET": 0x1A, "RBRACKET": 0x1B, "ENTER": 0x1C,
    "CTRL": 0x1D, "A": 0x1E, "S": 0x1F, "D": 0x20, "F": 0x21, "G": 0x22, "H": 0x23,
    "J": 0x24, "K": 0x25, "L": 0x26, "SEMICOLON": 0x27, "QUOTE": 0x28, "BACKQUOTE": 0x29,
    "SHIFT": 0x2A, "BACKSLASH": 0x2B, "Z": 0x2C, "X": 0x2D, "C": 0x2E, "V": 0x2F,
    "B": 0x30, "N": 0x31, "M": 0x32, "COMMA": 0x33, "PERIOD": 0x34, "SLASH": 0x35,
    "RSHIFT": 0x36, "ALT": 0x38, "SPACE": 0x39, "CAPSLOCK": 0x3A,
    "F1": 0x3B, "F2": 0x3C, "F3": 0x3D, "F4": 0x3E, "F5": 0x3F, "F6": 0x40,
    "F7": 0x41, "F8": 0x42, "F9": 0x43, "F10": 0x44, "F11": 0x57, "F12": 0x58,
}

_EXTENDED = {
    "RCTRL": 0x1D, "RALT": 0x38,
    "HOME": 0x47, "UP": 0x48, "PAGEUP": 0x49, "LEFT": 0x4B, "RIGHT": 0x4D,
    "END": 0x4F, "DOWN": 0x50, "PAGEDOWN": 0x51, "INSERT": 0x52, "DELETE": 0x53,
}

ALIASES = {"CONTROL": "CTRL", "LCTRL": "CTRL", "LALT": "ALT", "LSHIFT": "SHIFT",
           "ESCAPE": "ESC", "RETURN": "ENTER", "PGUP": "PAGEUP", "PGDN": "PAGEDOWN",
           "DEL": "DELETE", "INS": "INSERT"}


def lookup(name: str) -> tuple[int, bool]:
    key = str(name).strip().upper()
    key = ALIASES.get(key, key)
    if key in _BASE:
        return _BASE[key], False
    if key in _EXTENDED:
        return _EXTENDED[key], True
    raise KeyError(f"不支持的按键: {name}")
