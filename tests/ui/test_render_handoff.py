"""Verify the host/editor journey, persistence boundary, and child lifecycle."""
from dataclasses import replace
from pathlib import Path
import time

import pytest

from src.ui.demo import DemoBackend
from src.ui.window import M7Window
from src.ui.render_routes import generate


MAP = Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json"


def settle(app, predicate, timeout=3):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def host(app, paths):
    w = M7Window(DemoBackend(), paths, render_map=MAP)
    w.show()
    w.poller.close()
    w.apply_snapshot(w.backend.snapshot())
    w.nav.setCurrentRow(2)
    app.processEvents()
    return w


def select(editor, mode, ids):
    editor.group.button(0 if mode == "single" else 1).setChecked(True)
    editor.mode_changed()
    for pid in ids:
        editor.pick(pid)
    editor.accept_plan(generate(editor.bundle.graph, ids, editor.bundle.walk_speed, mode))


@pytest.mark.parametrize("mode,ids", [("single",[50]), ("multi",[50,39,27])])
def test_save_returns_to_host_and_reopens_same_route(app, paths, mode, ids):
    w = host(app, paths)
    original = w.backend.snapshot()
    try:
        w.render_open_btn.click()
        editor = w.render_editor
        assert editor.isWindow() and editor.parent() is w
        w.open_render_editor()
        assert w.render_editor is editor  # one owned editor, not multiple copies
        editor.name.setText("高清离线草稿")
        select(editor, mode, ids)
        assert editor.save_btn.text() == "保存并返回"
        editor.save_btn.click()
        app.processEvents()
        assert w.render_editor is None
        assert w.nav.currentRow() == 2 and w.map_workspace.currentIndex() == 1
        assert w.render_panel.route["name"] == "高清离线草稿"
        assert w.render_panel.canvas.selected == ids
        assert w.render_panel.canvas.plan.closed
        # 每圈秒数由生产规划器给出，断言显示值与规划结果一致，不写死历史数值。
        expected = generate(w.render_panel.canvas.bundle.graph, ids,
                            w.render_panel.canvas.bundle.walk_speed, mode).loop_seconds
        assert f"{expected:.1f}" in w.render_panel.details.text()
        # 启动按钮现在可用（走桥接）；主控制台自身的启动按钮仍需真实后端才启用。
        assert w.render_panel.start_btn.isEnabled() and not w.start_btn.isEnabled()
        assert w.backend.snapshot().topology == original.topology
        assert w.backend.snapshot().system["map_id"] == original.system["map_id"]
        assert not w.backend.snapshot().combat["running"]
        w.resize(1000,680)
        app.processEvents()
        app.processEvents()
        canvas = w.render_panel.canvas
        visible = canvas.mapToScene(canvas.viewport().rect()).boundingRect().adjusted(-1,-1,1,1)
        assert visible.contains(canvas.sceneRect())  # compact resizing retains the complete map
        saved = w.render_panel.route.copy()
        w.render_panel.edit_btn.click()
        editor = w.render_editor
        assert editor.name.text() == saved["name"] and editor.ids() == ids and editor.mode() == mode
        settle(app, lambda: editor.plan is not None)
        assert editor.plan.platforms == tuple(ids)
        editor.name.setText("未保存的新名称")
        editor.close()
        app.processEvents()
        assert w.render_panel.route == saved  # cancellation does not alter the selected draft
        w.apply_snapshot(w.backend.snapshot())
        assert w.render_panel.route == saved  # polling must not replace HD data with demo topology
    finally:
        w.close()


def test_failed_save_cannot_return_or_change_host_selection(app, paths, monkeypatch):
    w = host(app, paths)
    try:
        w.open_render_editor()
        editor = w.render_editor
        select(editor, "single", [50])
        def fail(route, **kwargs):
            raise OSError("写入失败")
        monkeypatch.setattr(editor.store, "save", fail)
        editor.save_btn.click()
        assert w.render_editor is editor and w.render_panel.route is None
        assert "保存失败" in editor.status.text()
        assert w.map_workspace.currentIndex() == 0
    finally:
        w.close()


def test_read_only_and_running_disable_edit_and_close_cleans_child(app, paths):
    w = host(app, paths)
    try:
        w.read_only = True
        w.open_render_editor()
        assert w.render_editor is None
        w.read_only = False
        w.backend.set_scenario("running")
        w.apply_snapshot(w.backend.snapshot())
        assert not w.render_open_btn.isEnabled()
        w.open_render_editor()
        assert w.render_editor is None
        w.backend.set_scenario("idle")
        w.apply_snapshot(w.backend.snapshot())
        w.open_render_editor()
        editor = w.render_editor
        w.apply_snapshot(replace(w.backend.snapshot(), combat={"running":False, "action_running":True}))
        assert not editor.root.isEnabled()
        w.close()
        assert w.render_editor is None and editor._closed
        assert not editor.timer.isActive() and not editor.single_timer.isActive()
    finally:
        w.close()


def test_mismatched_handoff_keeps_editor_open(app, paths):
    w = host(app, paths)
    try:
        w.open_render_editor()
        editor = w.render_editor
        select(editor, "single", [50])
        editor.save()
        w.open_render_editor()
        editor = w.render_editor
        settle(app, lambda: editor.plan is not None)
        route = dict(w.render_panel.route, topology_signature="changed")
        editor.store.save(route)
        w._render_saved(route, editor.bundle, editor.plan)
        assert w.render_editor is editor
        assert w.render_panel.route["topology_signature"] != "changed"
        assert "返回失败" in editor.status.text()
    finally:
        w.close()
