"""纯双机硬件输入（ESP32 固件 4）审计：正式代码零软件模拟输入、零游戏内存访问。"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from src.input.esp32_hid import CMD_MOVE_REL, FW_VERSION, Esp32Hid
from src.input.esp32_mouse import Esp32Mouse
from tests.core.test_esp32_hid import FakeSerial, hid

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

# 会往系统里注入键鼠事件的 Win32 接口（纯双机架构下整个 src/ 0 允许）
INPUT_APIS = {"SendInput", "keybd_event", "mouse_event", "SetCursorPos", "BlockInput",
              "PostMessage", "PostMessageA", "PostMessageW", "SendMessage", "SendMessageA", "SendMessageW"}
# 第三方模拟输入库：正式代码一个都不准导入
INPUT_LIBS = {"pyautogui", "pynput", "pydirectinput", "keyboard", "mouse", "win32api", "win32gui",
              "interception", "autoit", "ahk"}
# 读写其他进程内存
MEMORY_APIS = {"ReadProcessMemory", "WriteProcessMemory", "VirtualQueryEx", "NtReadVirtualMemory",
               "NtWriteVirtualMemory"}
MEMORY_LIBS = {"pymem", "ReadWriteMemory", "frida"}


def names_used(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
            found.add(node.value)
    return found


def top_imports(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def parsed(*folders: Path):
    for folder in folders:
        if not folder.exists():
            continue
        for path in sorted(folder.rglob("*.py")):
            yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_zero_software_input_apis_anywhere_in_src():
    violations = []
    for relative, tree in parsed(SRC):
        bad = names_used(tree) & INPUT_APIS
        if bad:
            violations.append(f"{relative}: {sorted(bad)}")
        libs = top_imports(tree) & INPUT_LIBS
        if libs:
            violations.append(f"{relative}: 导入了模拟输入库 {sorted(libs)}")
    assert not violations, "正式代码严禁任何软件模拟输入 API:\n" + "\n".join(violations)


def test_no_game_memory_access_anywhere():
    violations = []
    for relative, tree in parsed(SRC, ROOT / "scripts", ROOT / "tools"):
        bad = (names_used(tree) & MEMORY_APIS) | (top_imports(tree) & MEMORY_LIBS)
        if bad:
            violations.append(f"{relative}: {sorted(bad)}")
    assert not violations, "不准读写游戏内存:\n" + "\n".join(violations)


EXERCISED = {"move", "cursor", "client_to_screen", "key_down", "flush", "resync",
             "screen_px", "begin_home", "nudge", "end_home"}


def exercise(mouse: Esp32Mouse) -> None:
    mouse.move(700, 400)
    mouse.move(760, 380)
    mouse.cursor()
    mouse.client_to_screen(1234, 10, 20)
    mouse.key_down("F7")
    mouse.resync((800, 450))
    mouse.flush()
    mouse.screen_px()
    if mouse.begin_home():
        mouse.nudge(-50, -50)
        mouse.end_home((0, 0))


def test_exercise_covers_every_public_mouse_method():
    public = {name for name, _ in inspect.getmembers(Esp32Mouse, inspect.isfunction)
              if not name.startswith("_")}
    assert public == EXERCISED, f"Esp32Mouse 有方法没在测试里走到: {sorted(public - EXERCISED)}"


def test_hardware_mouse_sends_relative_hid_frames(tmp_path, monkeypatch):
    monkeypatch.setattr("src.input.esp32_mouse.is_key_down", lambda _name: False)
    ser = FakeSerial(version=FW_VERSION)
    device = hid(ser)
    device.ensure_ready()
    mouse = Esp32Mouse(device, screen_size=(1920, 1080), client_origin=lambda: (277, 167),
                       store=tmp_path / "mouse_position.json")
    mouse.last_sent = (600, 400)
    try:
        exercise(mouse)
    finally:
        device.close()
    assert ser.sent(CMD_MOVE_REL), "移动应该走 ESP32 相对位移帧"


def test_make_input_backend_requires_esp32():
    from src.core import make_input_backend
    assert isinstance(make_input_backend({"backend": "esp32"}), Esp32Hid)
    with pytest.raises(ValueError, match="esp32"):
        make_input_backend({"backend": "sendinput"})
