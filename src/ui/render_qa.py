"""Repeatable offscreen captures for the native patrol editor; no elevation/control."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
import time
from PySide6.QtWidgets import QApplication
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.render_editor import RenderEditor
from src.ui.render_routes import generate


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--map", type=Path, required=True)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    load_fonts()
    root = Path(__file__).resolve().parents[2]/".runtime/m7/qa/render"
    root.mkdir(parents=True, exist_ok=True)
    w = RenderEditor(PreviewPaths(root/"session"), args.map)
    try:
        w.show()
        for _ in range(10):
            app.processEvents()
            time.sleep(.01)
        w.grab().save(str(root/"empty.png"))
        for pid in (50,39,27):
            w.pick(pid)
        app.processEvents()
        w.canvas.fit()
        w.grab().save(str(root/"selection.png"))
        w.accept_plan(generate(w.bundle.graph,w.ids(),w.bundle.walk_speed))
        app.processEvents()
        w.grab().save(str(root/"generated.png"))
        w.tabs.setCurrentIndex(1)
        w.actions.setCurrentRow(5)
        app.processEvents()
        w.grab().save(str(root/"action.png"))
        w.resize(1080,720)
        w.canvas.fit()
        app.processEvents()
        w.grab().save(str(root/"compact.png"))
        w.resize(1280,800)
        w.group.button(0).setChecked(True)
        w.mode_changed()
        w.tabs.setCurrentIndex(0)
        w.accept_plan(generate(w.bundle.graph,w.ids(),w.bundle.walk_speed,"single"))
        w.canvas.fit()
        app.processEvents()
        w.grab().save(str(root/"single.png"))
        w.canvas.zoom(1.5)
        app.processEvents()
        w.grab().save(str(root/"single-zoom.png"))
        w.canvas.fit()
        w.details_btn.setChecked(True)
        app.processEvents()
        w.grab().save(str(root/"single-details.png"))
        w.details_btn.setChecked(False)
        w.resize(1080,720)
        w.canvas.fit()
        app.processEvents()
        w.grab().save(str(root/"single-compact.png"))
        w.details_btn.setChecked(True)
        app.processEvents()
        w.grab().save(str(root/"single-details-compact.png"))
        w.details_btn.setChecked(False)
        w.clear()
        app.processEvents()
        w.grab().save(str(root/"single-empty.png"))
    finally:
        w.close()
    print(root)


if __name__ == "__main__":
    main()
