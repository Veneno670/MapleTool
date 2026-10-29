"""Native, offline captures of the host → HD editor → selected draft journey."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
import uuid

from PySide6.QtWidgets import QApplication
from src.ui.demo import DemoBackend
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.render_routes import generate
from src.ui.window import M7Window


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--map", type=Path, required=True)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    load_fonts()
    root = Path(__file__).resolve().parents[2]/".runtime/m7/qa/handoff"
    root.mkdir(parents=True, exist_ok=True)
    backend = DemoBackend()
    backend.set_allowed(True)
    w = M7Window(backend, PreviewPaths(root/"session"/uuid.uuid4().hex), render_map=args.map)
    w.poller.close()
    w.tick_timer.stop()

    def capture(name):
        app.processEvents()
        app.processEvents()
        w.grab().save(str(root/(name+".png")))

    try:
        w.show()
        w.apply_snapshot(backend.snapshot())
        w.nav.setCurrentRow(2)
        capture("host-current")
        w.resize(1000,680)
        capture("host-current-compact")
        w.resize(1280,800)
        w.map_workspace.setCurrentIndex(1)
        capture("host-empty")
        w.render_panel.edit_btn.click()
        editor = w.render_editor
        editor.group.button(0).setChecked(True)
        editor.mode_changed()
        editor.pick(50)
        editor.accept_plan(generate(editor.bundle.graph, [50], editor.bundle.walk_speed, "single"))
        app.processEvents()
        editor.canvas.fit()
        app.processEvents()
        editor.grab().save(str(root/"editor-single.png"))
        editor.resize(1080,720)
        app.processEvents()
        editor.canvas.fit()
        app.processEvents()
        editor.grab().save(str(root/"editor-single-compact.png"))
        editor.save_btn.click()
        capture("host-single")
        w.resize(1000,680)
        capture("host-single-compact")
        w.resize(1280,800)
        w.render_panel.edit_btn.click()
        editor = w.render_editor
        editor.clear()
        editor.group.button(1).setChecked(True)
        editor.mode_changed()
        for pid in (50,39,27):
            editor.pick(pid)
        editor.accept_plan(generate(editor.bundle.graph, editor.ids(), editor.bundle.walk_speed))
        editor.save_btn.click()
        capture("host-multi")
        w.resize(1000,680)
        capture("host-multi-compact")
        w.map_workspace.setCurrentIndex(0)
        capture("host-current-after")
    finally:
        w.close()
        app.processEvents()
    print(root)


if __name__ == "__main__":
    main()
