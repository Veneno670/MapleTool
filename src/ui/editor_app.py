"""独立巡逻路线编辑器入口（scripts/launchers/run_m7_patrol_editor.cmd）。不连接游戏或控制台核心。"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MAPLETOOL 巡逻路线编辑器")
    # 兼容旧启动脚本传入的模式开关；编辑器是唯一模式。
    parser.add_argument("--patrol-editor", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--map", type=Path, help="打开时加载的 map.json")
    args = parser.parse_args(argv)
    from src.ui.launcher import admin, launch
    if not admin():
        return launch(list(argv) if argv is not None else sys.argv[1:])
    from PySide6.QtWidgets import QApplication
    from src.ui.icons import load_fonts, use_app_icon
    from src.ui.paths import PreviewPaths
    from src.ui.render.editor import RenderEditor
    app = QApplication.instance() or QApplication(sys.argv[:1])
    load_fonts()
    use_app_icon(app)
    # 正式路线写入控制台读取的 data/maps。
    window = RenderEditor(PreviewPaths(ROOT / ".runtime" / "m7"), args.map, data_root=ROOT / "data" / "maps")
    window.show()
    try:
        return app.exec()
    finally:
        window.close()


if __name__ == "__main__":
    raise SystemExit(main())
