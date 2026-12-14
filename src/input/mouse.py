"""本机（PC1）物理热键状态只读查询（GetAsyncKeyState）；绝不注入任何本机鼠标或键盘输入。"""
from __future__ import annotations

import sys

_VK = {**{f"F{i}": 0x6F + i for i in range(1, 13)}, "ESC": 0x1B, "PAUSE": 0x13}
_u32 = None


def is_key_down(name: str) -> bool:
    global _u32
    if sys.platform != "win32":
        return False
    vk = _VK.get(str(name).upper())
    if not vk:
        return False
    try:
        if _u32 is None:
            import ctypes
            _u32 = ctypes.windll.user32
        return bool(_u32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return False
