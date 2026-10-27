"""Offline native evidence for route management; isolated QA drafts only."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
import time
import uuid

from PySide6.QtWidgets import QApplication
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.render_routes import generate
from src.ui.window import M7Window


def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--map",type=Path,required=True)
    args=parser.parse_args()
    app=QApplication.instance() or QApplication([])
    load_fonts()
    root=Path(__file__).resolve().parents[2]/".runtime/m7/qa/library"
    root.mkdir(parents=True,exist_ok=True)
    paths=PreviewPaths(root/"sessions"/uuid.uuid4().hex)
    w=M7Window(None,paths,render_map=args.map)

    def capture(name):
        app.processEvents();app.processEvents()
        w.grab().save(str(root/(name+".png")))

    try:
        w.show();w.poller.close();w.apply_snapshot(w.backend.snapshot())
        w.nav.setCurrentRow(2);w.open_render_editor()
        e=w.render_editor
        e.group.button(0).setChecked(True);e.mode_changed();e.pick(50)
        e.accept_plan(generate(e.bundle.graph,[50],e.bundle.walk_speed,"single"))
        e.save()
        capture("selected")
        identity=(w.render_panel.route["map_id"],w.render_panel.route["name"])
        w.rename_render_route(identity,"工地 P50 往返")
        identity=(identity[0],"工地 P50 往返")
        capture("renamed")
        w.close()
        w=M7Window(None,paths)
        w.show();w.nav.setCurrentRow(2)
        deadline=time.monotonic()+15
        while not w.render_panel.plan and time.monotonic()<deadline:
            app.processEvents();time.sleep(.01)
        assert w.render_panel.plan
        capture("restored")
        duplicate=dict(w.render_panel.route,name="已有路线")
        w.render_library.store.save(duplicate);w.refresh_render_catalog(identity)
        w.rename_render_route(identity,"已有路线")
        capture("name-conflict")
        changed=dict(w.render_panel.route,topology_signature="changed")
        w.render_library.store.save(changed)
        w._render_watch_at=0;w._poll_render_library()
        w.resize(1000,680)
        capture("invalid-compact")
        w.load_render_route(identity)
        deadline=time.monotonic()+15
        while w._render_future and time.monotonic()<deadline:
            app.processEvents();time.sleep(.01)
        assert w.render_panel.plan is None
        capture("invalid-loaded")
        w.delete_render_route(identity)
        capture("deleted")
    finally:
        w.close();app.processEvents()
    print(root)


if __name__=="__main__":
    main()
