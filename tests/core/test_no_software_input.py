"""用硬件输入（ESP32）时不准走软件模拟输入；正式代码不准读游戏内存。

能产生键鼠输入的 Win32 接口只允许出现在单机软件后端的两个文件里：
  src/input/input_driver.py   SendInputBackend（input.backend: sendinput）
  src/input/mouse.py          Win32Mouse（单机软件鼠标）
ESP32 鼠标继承 Win32Mouse：基类里凡是直接调这些接口的方法，子类都必须改写，否则以后给基类加个
右键、滚轮，单机 + ESP32 时就会悄悄发软件输入。运行时再把 user32 换成「一调输入接口就报错」的
替身，把 Esp32Mouse 的方法在固件 2/3、单机/双机下都走一遍。
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from src.input.esp32_hid import CMD_BUTTON, CMD_MOVE, CMD_MOVE_REL, Esp32Hid
from src.input.esp32_mouse import Esp32Mouse
from src.input.input_driver import SendInputBackend
from src.input.mouse import Win32Mouse
from tests.core.test_esp32_hid import FakeSerial, hid

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

# 会往系统里注入键鼠事件的 Win32 接口
INPUT_APIS = {"SendInput", "keybd_event", "mouse_event", "SetCursorPos", "BlockInput",
              "PostMessage", "PostMessageA", "PostMessageW", "SendMessage", "SendMessageA", "SendMessageW"}
# 已登记的软件后端：文件 → 允许用的接口
SOFTWARE_BACKENDS = {
    "src/input/input_driver.py": {"SendInput"},
    "src/input/mouse.py": {"SetCursorPos", "mouse_event"},
}
# 第三方模拟输入库：正式代码一个都不准导入
INPUT_LIBS = {"pyautogui", "pynput", "pydirectinput", "keyboard", "mouse", "win32api", "win32gui",
              "interception", "autoit", "ahk"}
# 读写其他进程内存
MEMORY_APIS = {"ReadProcessMemory", "WriteProcessMemory", "VirtualQueryEx", "NtReadVirtualMemory",
               "NtWriteVirtualMemory"}
MEMORY_LIBS = {"pymem", "ReadWriteMemory", "frida"}


def names_used(tree: ast.AST) -> set[str]:
    """源码里出现的标识符：属性名、变量名，以及恰好等于接口名的字符串（getattr(u32, "SendInput")）。"""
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
        for path in sorted(folder.rglob("*.py")):
            yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_software_input_apis_only_in_registered_backends():
    violations = []
    for relative, tree in parsed(SRC):
        bad = (names_used(tree) & INPUT_APIS) - SOFTWARE_BACKENDS.get(relative, set())
        if bad:
            violations.append(f"{relative}: {sorted(bad)}")
        libs = top_imports(tree) & INPUT_LIBS
        if libs:
            violations.append(f"{relative}: 导入了模拟输入库 {sorted(libs)}")
    assert not violations, "软件输入只能放在已登记的单机后端里:\n" + "\n".join(violations)


def test_no_game_memory_access_anywhere():
    violations = []
    for relative, tree in parsed(SRC, ROOT / "scripts", ROOT / "tools"):
        bad = (names_used(tree) & MEMORY_APIS) | (top_imports(tree) & MEMORY_LIBS)
        if bad:
            violations.append(f"{relative}: {sorted(bad)}")
    assert not violations, "不准读写游戏内存:\n" + "\n".join(violations)


def test_hardware_mouse_overrides_every_software_input_method():
    """基类里直接调输入接口的方法（现在是 move、_left），Esp32Mouse 都要自己实现。"""
    tree = ast.parse(inspect.getsource(Win32Mouse))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    direct = {node.name for node in cls.body
              if isinstance(node, ast.FunctionDef) and names_used(node) & INPUT_APIS}
    assert direct >= {"move", "_left"}          # 扫描本身要找得到它们，否则这条测试就失效了
    missing = sorted(name for name in direct if name not in Esp32Mouse.__dict__)
    assert not missing, f"Esp32Mouse 没改写这些会发软件输入的方法: {missing}"


class NoInputUser32:
    """user32 替身：读状态的接口返回 0，产生输入的接口一调就报错。"""

    def __init__(self):
        self.read = []

    def __getattr__(self, name):
        if name in INPUT_APIS:
            def refuse(*_args):
                raise AssertionError(f"ESP32 模式调用了软件输入 {name}")
            return refuse

        def read_only(*_args):
            self.read.append(name)
            return 0
        return read_only


# Esp32Mouse 的每个公开方法都要在下面走到；新增方法时这里也要登记
EXERCISED = {"move", "click", "cursor", "client_to_screen", "key_down", "flush", "resync",
             "screen_px", "begin_home", "nudge", "end_home"}


def exercise(mouse: Esp32Mouse) -> None:
    mouse.move(700, 400)
    mouse.move(760, 380)
    mouse.click(800, 450)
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
    public = {name for name, value in inspect.getmembers(Esp32Mouse, inspect.isfunction)
              if not name.startswith("_")}
    assert public == EXERCISED, f"Esp32Mouse 有方法没在测试里走到: {sorted(public - EXERCISED)}"


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("dual_pc", [False, True])
def test_hardware_mouse_never_calls_software_input(tmp_path, version, dual_pc):
    ser = FakeSerial(version=version)
    device = hid(ser)
    device.ensure_ready()
    kwargs = dict(screen_size=(1920, 1080), client_origin=lambda: (277, 167),
                  store=tmp_path / "mouse_position.json") if dual_pc else dict(screen_size=(1920, 1080))
    mouse = Esp32Mouse(device, **kwargs)
    if dual_pc:
        mouse.last_sent = (600, 400)             # 双机相对鼠标要先知道光标在哪才会移动
    guard = mouse.u32 = NoInputUser32()
    try:
        exercise(mouse)
    finally:
        device.close()
    moved = ser.sent(CMD_MOVE_REL if version >= 3 else CMD_MOVE)
    assert moved, "移动应该走 ESP32"
    assert len(ser.sent(CMD_BUTTON)) == 2, "点击应该走 ESP32（按下 + 松开）"
    assert "GetAsyncKeyState" in guard.read          # 读键状态仍然用 Win32，它不产生输入


def test_esp32_backend_never_builds_sendinput(monkeypatch):
    from src.core import make_input_backend

    def refuse(*_args, **_kwargs):
        raise AssertionError("ESP32 模式创建了 SendInput 后端")

    monkeypatch.setattr(SendInputBackend, "__init__", refuse)
    for remote in (False, True):
        assert isinstance(make_input_backend({"backend": "esp32"}, remote=remote), Esp32Hid)


def test_core_with_esp32_uses_hardware_for_every_input(tmp_path, monkeypatch):
    """整个核心建起来（测谎鼠标、平时挪鼠标、按键）都不碰软件输入。"""
    from src.common.config import load_config
    from src.core import ConsoleCore

    def refuse(*_args, **_kwargs):
        raise AssertionError("ESP32 模式创建了 SendInput 后端")

    monkeypatch.setattr(SendInputBackend, "__init__", refuse)
    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["window"]["title"] = "__no_such_window__"
    core = ConsoleCore(cfg, input_backend=hid(FakeSerial()))
    try:
        assert isinstance(core.driver.backend, Esp32Hid)
        assert isinstance(core.mouse.backend, Esp32Mouse)
        if core.idle_mouse is not None:
            assert core.idle_mouse.backend is core.mouse.backend
    finally:
        core.shutdown()


def test_guard_really_refuses():
    """替身本身要能拦住：直接调基类方法必须报错（防止替身失效让上面的测试白过）。"""
    mouse = Win32Mouse()
    mouse.u32 = NoInputUser32()
    with pytest.raises(AssertionError):
        mouse.move(1, 1)
    with pytest.raises(AssertionError):
        mouse._left(True)
