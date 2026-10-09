"""控制台入口：python -m src.app（需以管理员权限运行，见 run_console.cmd）。"""

from __future__ import annotations

import logging
import sys

from src.window import win32


def main() -> int:
    win32.enable_dpi_awareness()  # 必须早于任何窗口几何调用与 QApplication

    from PySide6.QtWidgets import QApplication

    from src.bridge.server import BridgeServer
    from src.common.config import load_config, runtime_dir
    from src.common.logging_setup import setup_logging
    from src.core import ConsoleCore
    from src.ui.main_window import MainWindow

    cfg = load_config()
    runtime = runtime_dir(cfg)
    setup_logging(runtime)
    log = logging.getLogger("app")

    core = ConsoleCore(cfg)
    core.start()
    bcfg = cfg["bridge"]
    bridge = BridgeServer(core, bcfg["host"], int(bcfg["port"]), runtime / "bridge.json")
    bridge.start()

    app = QApplication(sys.argv)
    window = MainWindow(core, f"http://{bridge.host}:{bridge.port}")
    window.show()
    if not win32.is_admin():
        log.warning("未以管理员权限运行：游戏将收不到按键")
    try:
        return app.exec()
    finally:
        bridge.stop()
        core.shutdown()


if __name__ == "__main__":
    sys.exit(main())
