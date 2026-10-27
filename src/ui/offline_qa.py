"""原生Qt离线回放/资源页面截图，可在独立进程中模拟DPI。"""
import argparse
import os
from pathlib import Path
import json
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("1", "1.25", "1.5"), default="1")
    args = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = args.scale
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QApplication
    from src.ui.icons import load_fonts
    from src.ui.paths import PreviewPaths
    from src.ui.replay import ReplayBackend
    from src.ui.resources import load_resources
    from src.ui.window import M7Window
    root = Path(__file__).resolve().parents[2]
    report = json.loads((root / ".runtime/m7/offline-report.json").read_text(encoding="utf-8"))
    output = root / ".runtime/m7/qa"
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    load_fonts()
    resources = load_resources(root / "src/ui/fixtures/resources-v1.json")
    for name in ("replay", "resources", "resume"):
        from src.ui.demo import DemoBackend
        backend = ReplayBackend(report["case"]) if name == "replay" else None
        if backend:
            backend.seek(4000)
        if name == "resume":
            backend = DemoBackend("running", clock=lambda: 0.)
            backend.simulate_m6("active"); backend.simulate_m6("idle")
        w = M7Window(backend, PreviewPaths(output / (name+"-session")), resources if name == "resources" else None)
        try:
            w.show()
            for _ in range(30):
                app.processEvents()
                time.sleep(.01)
            for page in ((0, 4) if name == "replay" else (0, 5, 6) if name == "resume" else (2, 3)):
                w.nav.setCurrentRow(page)
                for _ in range(5):
                    app.processEvents()
                rect = QRect(w.emergency_btn.mapTo(w.centralWidget(), QPoint()), w.emergency_btn.size())
                if not w.centralWidget().rect().contains(rect):
                    raise RuntimeError("常驻操作条越出可见区域")
                w.grab().save(str(output / f"offline-{name}-{page}-{args.scale}.png"))
        finally:
            w.close()
    print("Offline Qt QA:", args.scale, output)


if __name__ == "__main__":
    main()
