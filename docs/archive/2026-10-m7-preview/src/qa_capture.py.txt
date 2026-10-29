"""可重复的原生 Qt 离线设计验收；仅写 .runtime/m7/qa/。"""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from dataclasses import replace
from pathlib import Path
import time
from PySide6.QtWidgets import QApplication
from src.ui.demo import DemoBackend
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.window import M7Window
from src.ui.contracts import UiEvent


def main():
    app = QApplication.instance() or QApplication([])
    load_fonts()
    root = Path(__file__).resolve().parents[2] / ".runtime/m7/qa"
    root.mkdir(parents=True, exist_ok=True)
    b = DemoBackend()
    b.set_allowed(True)
    w = M7Window(b, PreviewPaths(root / "session"))
    try:
        w.show()
        for _ in range(20):
            app.processEvents()
            time.sleep(.01)
        w.poller.close()
        w.tick_timer.stop()
        w.apply_snapshot(b.snapshot())
        for width, height in [(1000, 680), (1280, 800), (1600, 1000)]:
            w.resize(width, height)
            for index, name in enumerate(["overview", "preview", "map", "settings", "diagnostics", "anticheat", "tools"]):
                w.nav.setCurrentRow(index)
                app.processEvents()
                w.grab().save(str(root / f"{name}-{width}.png"))
        w.resize(1280, 800)
        for scenario, page in [("no_window", 0), ("no_window", 1), ("stale", 1),
                               ("error", 0), ("focus_lost", 0)]:
            b.set_scenario(scenario)
            w.nav.setCurrentRow(page)
            w.apply_snapshot(b.snapshot())
            app.processEvents()
            w.grab().save(str(root / f"{scenario}-page{page}.png"))
        b.set_scenario("idle")
        w.nav.setCurrentRow(2)
        w.apply_snapshot(replace(b.snapshot(), topology={}))
        app.processEvents()
        w.grab().save(str(root / "map-empty.png"))
        value = b.snapshot()
        combat = dict(value.combat, sweep=dict(value.combat["sweep"], phase="tower"))
        w.apply_snapshot(replace(value, combat=combat))
        app.processEvents()
        w.grab().save(str(root / "map-tower.png"))
        w.nav.setCurrentRow(4)
        w._m6("active")
        w._events(b.drain_events(100))
        w._events([UiEvent(time.time(), "diagnostic",
            {"message":"长中文提示测试：" + "请检查模拟窗口、前台与导航状态。" * 12})])
        app.processEvents()
        w.grab().save(str(root / "m6-long-message.png"))
        w.nav.setCurrentRow(3)
        w.settings.key_edits["attack"].setText("INVALID")
        w.settings.save()
        app.processEvents()
        w.grab().save(str(root / "config-error.png"))
        # Below minimum design viewport: permanent controls remain reachable.
        w.resize(1000, 680)
        w.nav.setCurrentRow(0)
        w.apply_snapshot(b.snapshot())
        app.processEvents()
        w.grab().save(str(root / "overview-1000.png"))
    finally:
        w.close()
    try:
        from PIL import Image
    except ImportError:
        print("Qt screenshots saved; comparison composition requires optional Pillow.")
        return
    source = Path(__file__).resolve().parents[2] / "docs/m7-design/source-option-1.png"
    ref = Image.open(source).convert("RGB").resize((1280, 800), Image.Resampling.LANCZOS)
    actual = Image.open(root / "overview-1280.png").convert("RGB")
    canvas = Image.new("RGB", (2560, 800))
    canvas.paste(ref, (0, 0)); canvas.paste(actual, (1280, 0))
    canvas.save(root / "compare-final.png")
    for name, box in [("checks", (224, 390, 870, 690)), ("header", (0, 0, 1280, 150)),
                      ("controls", (0, 690, 1280, 800))]:
        left, right = ref.crop(box), actual.crop(box)
        canvas = Image.new("RGB", (left.width * 2, left.height))
        canvas.paste(left, (0, 0)); canvas.paste(right, (left.width, 0))
        canvas.save(root / f"compare-{name}.png")
    print(f"Native Qt screenshots and comparisons: {root}")


if __name__ == "__main__":
    main()
