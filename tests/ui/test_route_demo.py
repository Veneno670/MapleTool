from types import SimpleNamespace
from pathlib import Path

import pytest

from src.ui.route_demo import RouteDemo, RouteTimeline


def action(points, seconds, kind="sweep"):
    return SimpleNamespace(points=points,seconds=seconds,kind=kind,source=1,target=1)


def plan(actions, closed=True, error=""):
    return SimpleNamespace(actions=tuple(actions),closed=closed,error=error)


def route():
    return plan([action(((0,0),(3,4),(6,4)),8),action(((6,4),(0,0)),2)])


def test_timeline_follows_slope_vertices_and_action_boundaries():
    timeline = RouteTimeline(route())
    f = timeline.sample(4)
    assert f.position == pytest.approx((2.4,3.2))
    assert f.direction == pytest.approx((.6,.8))
    assert timeline.sample(6).position == pytest.approx((4,4))
    assert timeline.sample(8).index == 1
    final = timeline.sample(100)
    assert final.finished and final.position == (0,0)
    assert final.elapsed == 10


def test_repeated_segments_and_zero_duration_actions():
    timeline = RouteTimeline(plan([action(((0,0),(1,0),(0,0),(1,0)),3),action(((1,0),(0,0)),0)]))
    assert timeline.sample(2.5).position == pytest.approx((.5,0))
    assert timeline.sample(3).position == (0,0)
    assert timeline.sample(3).finished


@pytest.mark.parametrize("value", [plan([],False),plan([action(((0,0),(1,0)),1)],error="不可达"),
    plan([action(((0,0),(1,0)),0)]),plan([action(((0,0),(float('nan'),0)),1)])])
def test_invalid_timeline_rejected(value):
    with pytest.raises(ValueError):
        RouteTimeline(value)


def test_play_pause_speed_loop_completion_replay_and_scrub(app):
    widget = RouteDemo()
    received = []
    widget.frame_changed.connect(received.append)
    widget.set_plan(route())
    widget.play_btn.click()
    widget.timer.stop()  # Use deterministic dt rather than sleep-based assertions.
    widget.advance(2)
    assert widget.elapsed == 2 and received[-1].index == 0
    widget.play_btn.click()
    widget.advance(2)
    assert widget.elapsed == 2 and not widget.playing
    widget.speed.setCurrentIndex(2)
    widget.toggle()
    widget.timer.stop()
    widget.advance(1)
    assert widget.elapsed == 4
    widget.loop.setChecked(True)
    widget.advance(13)
    assert widget.elapsed == 0 and widget.playing  # Multiple complete loops preserve remainder.
    widget.loop.setChecked(False)
    widget.advance(6)
    assert received[-1].finished and not widget.playing and not widget.timer.isActive()
    widget.toggle()
    widget.timer.stop()
    assert widget.elapsed == 0 and widget.playing
    widget.progress.setValue(900)
    assert widget.elapsed == 9 and not widget.playing and received[-1].index == 1
    widget.reset_btn.click()
    widget.step_btn.click()
    assert widget.elapsed == 8 and received[-1].index == 1
    widget.set_plan(None)
    assert received[-1] is None and not widget.play_btn.isEnabled() and not widget.timer.isActive()
    widget.close()


def test_hiding_pauses_playback(app):
    widget = RouteDemo()
    widget.set_plan(route())
    widget.show()
    widget.toggle()
    widget.hide()
    assert not widget.playing and not widget.timer.isActive()
    widget.close()


def test_host_demo_does_not_control_backend_and_invalidation_cleans_marker(app, paths):
    from src.ui.demo import DemoBackend
    from src.ui.window import M7Window
    from src.ui.render_routes import generate
    map_path = Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json"
    backend = DemoBackend()
    window = M7Window(backend,paths,render_map=map_path)
    window.show()
    window.poller.close()
    window.tick_timer.stop()
    try:
        window.nav.setCurrentRow(2)
        window.open_render_editor()
        editor = window.render_editor
        editor.group.button(0).setChecked(True)
        editor.mode_changed()
        editor.pick(50)
        editor.accept_plan(generate(editor.bundle.graph,[50],editor.bundle.walk_speed,"single"))
        editor.demo.toggle()
        editor.demo.timer.stop()
        editor.demo.advance(5)
        assert editor.canvas.demo_marker is not None
        editor.name.setText("新的离线草稿")
        assert editor.demo.timeline is None and editor.canvas.demo_marker is None
        editor.accept_plan(generate(editor.bundle.graph,[50],editor.bundle.walk_speed,"single"))
        editor.save_btn.click()
        panel = window.render_panel
        before = backend.snapshot()
        files = {p:p.read_bytes() for p in paths.root.rglob('*.json')}
        assert files
        panel.demo.toggle()
        panel.demo.timer.stop()
        panel.demo.advance(4)
        assert panel.canvas.demo_marker is not None
        assert not backend.snapshot().combat['running']
        assert backend.snapshot().topology == before.topology
        assert files == {p:p.read_bytes() for p in paths.root.rglob('*.json')}
        assert panel.start_btn.isEnabled()   # 演示播放不会改动启动按钮，路线本身仍可启动
        panel.invalidate_selection("地图已变化")
        assert not panel.start_btn.isEnabled()
        assert panel.demo.timeline is None and panel.canvas.demo_marker is None
        assert not panel.demo.timer.isActive()
    finally:
        window.close()


def test_editor_source_changes_disable_demo_and_close_stops_timer(app,paths,monkeypatch):
    from src.ui.render_editor import RenderEditor
    from src.ui.render_routes import generate
    map_path = Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json"
    editor = RenderEditor(paths,map_path)
    editor.show()
    try:
        for pid in (50,39,27):
            editor.pick(pid)
        editor.accept_plan(generate(editor.bundle.graph,editor.ids(),editor.bundle.walk_speed))
        editor.demo.toggle()
        editor.demo.timer.stop()
        editor.demo.advance(10)
        editor.actions.setCurrentRow(1)
        assert not editor.demo.playing
        assert editor.demo.elapsed == editor.plan.actions[0].seconds
        marker = editor.canvas.demo_marker
        editor.demo.toggle()
        editor.demo.timer.stop()
        editor.demo.advance(.1)
        assert editor.canvas.demo_marker is marker  # Reuse the marker between frames of one action.
        monkeypatch.setattr(editor,"source_stamp",lambda _: ('changed',))
        editor._demo_source_check = 0
        editor.poll()
        assert editor.plan is None and editor.canvas.demo_marker is None
        assert not editor.demo.play_btn.isEnabled()
        assert "变化" in editor.status.text()
    finally:
        editor.close()
    assert not editor.demo.timer.isActive()
