"""Offline captures of route playback using the real map, with no game input."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
import uuid

from PySide6.QtWidgets import QApplication
from src.ui.demo import DemoBackend
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.window import M7Window
from src.ui.render_routes import generate


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--map",type=Path,required=True)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    load_fonts()
    root = Path(__file__).resolve().parents[2]/".runtime/m7/qa/demo"
    root.mkdir(parents=True,exist_ok=True)
    backend = DemoBackend()
    host = M7Window(backend,PreviewPaths(root/"sessions"/uuid.uuid4().hex),render_map=args.map)
    host.poller.close()
    host.tick_timer.stop()

    def capture(window,name):
        app.processEvents()
        app.processEvents()
        window.grab().save(str(root/(name+".png")))

    try:
        host.show()
        host.apply_snapshot(backend.snapshot())
        host.nav.setCurrentRow(2)
        host.map_workspace.setCurrentIndex(1)
        capture(host,"host-empty")
        for mode,ids in [("single",[50]),("multi",[50,39,27])]:
            host.open_render_editor()
            editor = host.render_editor
            editor.clear()
            editor.name.setText("演示路线"+mode)
            editor.group.button(0 if mode == "single" else 1).setChecked(True)
            editor.mode_changed()
            for pid in ids:
                editor.pick(pid)
            editor.accept_plan(generate(editor.bundle.graph,ids,editor.bundle.walk_speed,mode))
            app.processEvents()
            editor.canvas.fit()
            editor.demo.toggle()
            editor.demo.timer.stop()
            editor.demo.advance(10)
            capture(editor,"editor-"+mode+"-playing")
            editor.demo.pause()
            capture(editor,"editor-"+mode+"-paused")
            editor.resize(1080,720)
            editor.canvas.fit()
            capture(editor,"editor-"+mode+"-compact")
            editor.save_btn.click()
            panel = host.render_panel
            host.resize(1280,800)
            panel.demo.toggle()
            panel.demo.timer.stop()
            panel.demo.advance(10)
            capture(host,"host-"+mode+"-playing")
            if mode == "multi":
                for i,a in enumerate(panel.plan.actions):
                    if a.kind not in ("walk","sweep"):
                        start = panel.demo.timeline.ends[i-1] if i else 0
                        panel.demo.seek(start+a.seconds*.5)
                        capture(host,"host-transition")
                        break
            host.resize(1000,680)
            capture(host,"host-"+mode+"-compact")
            host.resize(1280,800)
            panel.demo.seek(panel.plan.seconds)
            capture(host,"host-"+mode+"-complete")
        host.render_panel.invalidate_selection("离线验收：模拟地图来源变化")
        capture(host,"host-invalid")
    finally:
        host.close()
    print(root)


if __name__ == "__main__":
    main()
