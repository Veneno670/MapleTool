"""M7 单平台定点（M8）：预览、参数面板、保存/载入与运行状态展示；离线，不控制游戏。"""
from pathlib import Path
import time

import pytest

from src.ui.render.routes import generate, load_bundle
from src.topology.model import Foothold, Platform, TopologyGraph

ROOT = Path(__file__).resolve().parents[2]


def graph(width=1000):
    return TopologyGraph("test", {i: Platform(i, [Foothold(i, 0, 0, 0, i*100, width, i*100, 0, 0)]) for i in (1, 2)},
                         [], [], [])


def wait(app, w, seconds=3):
    deadline = time.monotonic()+seconds
    while time.monotonic() < deadline and (w.future or w.plan is None):
        app.processEvents()
        time.sleep(.01)
    assert w.plan is not None


def test_generate_anchor_reports_midpoint_and_interval():
    plan = generate(graph(), [1], 100, "anchor", anchor={"interval_factor": 5})
    assert plan.closed and not plan.error and len(plan.actions) == 2
    assert plan.anchor["x"] == 500. and plan.anchor["interval_s"] == pytest.approx(5*13.6)
    fixed = generate(graph(), [1], 100, "anchor", anchor={"interval_s": 30, "sweep_laps": 3, "chase_on_platform": True})
    assert fixed.anchor["interval_s"] == 30. and fixed.anchor["sweep_laps"] == 3 and fixed.anchor["chase_on_platform"]
    bad = generate(graph(), [1], 100, "anchor", anchor={"tolerance_px": 190})
    assert not bad.closed and "容差" in bad.error
    assert generate(graph(), [1], 100, "single").anchor is None


def test_real_map_107000400_p34():
    bundle = load_bundle(ROOT/"data/maps/107000400/map.json")
    plan = generate(bundle.graph, [34], bundle.walk_speed, "anchor", cfg=bundle.cfg, guard=bundle.guard)
    assert plan.closed and not plan.error
    a = plan.anchor
    lo, hi = a["bounds"]
    assert lo <= a["x"] <= hi and abs(a["x"]-(lo+hi)/2) <= 40
    assert a["interval_s"] == pytest.approx(10*a["loop_seconds"], abs=.01)
    assert 20 <= a["tolerance_px"] <= 139


def test_real_map_200060000_p5_stationary_plan_can_save(app, paths):
    from src.ui.render.editor import RenderEditor
    w = RenderEditor(paths)
    try:
        w.bundle = w.canvas.bundle = load_bundle(ROOT/'data/maps/200060000/map.json')
        w.group.button(2).setChecked(True)
        w.mode_changed()
        w.pick(5)
        wait(app, w)
        assert w.plan.closed and not w.plan.error and len(w.plan.actions) == 2
        assert w.save_btn.isEnabled()
        assert w.demo.play_btn.isEnabled()
        assert [p['x'] for p in w.plan.anchor['sweep_points']] == [225., 245.]
        w.name.setText('P5定点测试')
        wait(app, w)
        w.save()
        saved = w.store.load('200060000', 'P5定点测试')
        assert saved['patrol_mode'] == 'anchor'
        assert saved['platforms'][0]['platform_id'] == 5
    finally:
        w.close()


def test_store_checks_anchor_fields(paths):
    from src.ui.patrol_store import check
    base = {"version": 1, "map_id": "1", "name": "a", "topology_signature": "s", "patrol_mode": "anchor",
            "platforms": [{"platform_id": 1, "pick": [0, 0], "x_range": None}]}
    check(dict(base, anchor={"sweep_laps": 2, "interval_s": 40, "chase_on_platform": False}))
    for bad in ({"sweep_laps": 0}, {"interval_s": -1}, {"chase_on_platform": 1}, {"unknown": 1}):
        with pytest.raises(ValueError):
            check(dict(base, anchor=bad))
    with pytest.raises(ValueError):
        check(dict(base, patrol_mode="single", anchor={}))


def test_editor_anchor_mode_preview_save_and_reload(app, paths):
    from src.ui.render.editor import RenderEditor
    from src.ui.render.routes import MapBundle
    w = RenderEditor(paths)
    try:
        w.bundle = w.canvas.bundle = MapBundle(Path("not-read"), graph(), 100, "anchor-test")
        w.show()
        w.group.button(2).setChecked(True)
        w.mode_changed()
        assert w.mode() == "anchor" and w.anchor_panel.isVisible() and w.single_scroll.isVisible()
        w.pick(1)
        wait(app, w)
        assert w.plan.anchor["x"] == 500. and w.canvas.anchor["x"] == 500.
        assert "每 136.0 秒巡逻 1 圈" in w.single_note.text()
        assert "定点 X 500" in w.anchor_panel.summary.text()
        # 手动固定秒数、圈数和小步追开关都会让预览失效并重算。
        w.anchor_panel.interval_mode.setCurrentIndex(1)
        w.anchor_panel.seconds.setValue(45)
        w.anchor_panel.laps.setValue(2)
        w.anchor_panel.chase.setChecked(True)
        w.anchor_panel.offset.setValue(40)
        assert w.plan is None
        wait(app, w)
        assert w.plan.anchor["interval_s"] == 45. and w.plan.anchor["sweep_laps"] == 2
        assert w.plan.anchor['x'] == 540. and w.canvas.anchor['x'] == 540.
        w.name.setText("定点预设")
        wait(app, w)
        w.save()
        saved = w.store.load("test", "定点预设")
        assert saved["patrol_mode"] == "anchor"
        assert saved["anchor"] == {"interval_factor": 10, "interval_s": 45, "sweep_laps": 2, "chase_on_platform": True, 'offset_px': 40}
        w.group.button(0).setChecked(True); w.mode_changed()
        assert not w.anchor_panel.isVisible()
        w.anchor_panel.set_values(None)
        w.load_saved()
        wait(app, w)
        assert w.mode() == "anchor" and w.anchor_panel.laps.value() == 2 and w.anchor_panel.chase.isChecked()
        assert w.anchor_panel.interval_mode.currentData() == "fixed" and w.anchor_panel.seconds.value() == 45
        assert w.anchor_panel.offset.value() == 40 and w.plan.anchor['x'] == 540.
    finally:
        w.close()


def test_workspace_editor_shows_anchor_panel(app, paths):
    from src.ui.workspace.routes import WorkspaceRouteEditor
    w = WorkspaceRouteEditor(paths, ROOT/"data/maps/107000400/map.json")
    try:
        w.show()
        assert not w.anchor_panel.isVisible()
        w.group.button(2).setChecked(True); w.mode_changed()
        w.pick(34)
        wait(app, w, 8)
        assert w.anchor_panel.isVisible() and w.direction.text().startswith("定点 · P34")
        assert "每" in w.duration.text() and "秒巡逻" in w.duration.text()
    finally:
        w.close()


def test_runtime_anchor_line():
    from src.ui.map_panel import anchor_line
    text = anchor_line({"state": "sweep", "sweep_progress": [1, 2], "next_sweep_in_s": 0., "sweeps": 3,
                        "recenter_count": 7})
    assert text.startswith("定点：定时巡逻（1/2 端）") and "已巡逻 3 次" in text
    assert "不定时巡逻" in anchor_line({"state": "hold", "next_sweep_in_s": None})
