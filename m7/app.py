"""独立入口，不导入生产核心或自动连接任何游戏。"""
import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="M7 独立控制台 · 仅模拟预览")
    parser.add_argument("--demo", action="store_true", help="使用模拟数据（唯一后端）")
    parser.parse_args(argv)
    from PySide6.QtWidgets import QApplication
    from m7.icons import load_fonts
    from m7.paths import PreviewPaths
    from m7.window import M7Window
    app = QApplication.instance() or QApplication(sys.argv[:1])
    load_fonts()
    paths = PreviewPaths(Path(__file__).resolve().parents[1] / ".runtime" / "m7")
    window = M7Window(None, paths)
    window.show()
    try:
        return app.exec()
    finally:
        window.close()


if __name__ == "__main__":
    raise SystemExit(main())
