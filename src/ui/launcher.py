"""Windows UI 入口：只请求 UAC，不保存凭据，不绕过系统确认。"""
from pathlib import Path
import subprocess
import sys

from src.common.os_env import is_admin as admin


def elevate(args, *, module='src.ui.host'):
    import ctypes
    root = str(Path(__file__).resolve().parents[2])
    params = subprocess.list2cmdline(["-m", module, *args])
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, root, 1)
    return result > 32


def launch(args, *, is_admin=admin, elevate=elevate, run_ui=None):
    if not is_admin():
        if not elevate(args):
            print("管理员授权被取消或启动失败；主界面未启动。")
            return 1
        return 0
    if run_ui is None:
        from src.ui.host import main
        run_ui = main
    return run_ui(args)


if __name__ == "__main__":
    raise SystemExit(launch(sys.argv[1:]))
