from dataclasses import replace
from src.ui.contracts import UiEvent


def test_event_buffer_is_bounded_and_reports_drops():
    from src.ui.diagnostics import EventBuffer
    buffer = EventBuffer(3)
    for i in range(7):
        buffer.append(UiEvent(i, "test", {"message": str(i)}))
    assert buffer.dropped_count == 4
    assert [e.payload["message"] for e in buffer.drain(10)] == ["4", "5", "6"]


def test_unknown_stats_and_m6_do_not_fabricate_normal(app, paths):
    from src.ui.diagnostics import DiagnosticsPanel
    from tests.ui.fakes.demo import DemoBackend
    panel = DiagnosticsPanel(paths)
    b = DemoBackend("no_window")
    panel.set_snapshot(b.snapshot())
    assert "暂无" in panel.stats.text()
    assert "估算击杀" in panel.stats.text()
    assert "未接入" in panel.m6_status.text()
    panel.accept_events([UiEvent(0, "lie_detector", {"state": "active", "message": "模拟测谎"})])
    assert "模拟" in panel.m6_status.text()
    panel.accept_events([UiEvent(1, "lie_detector", {"state": "idle", "message": "模拟结束"})])
    assert "人工" in panel.m6_status.text()
    assert not b.snapshot().combat["running"]
    panel.close()


def test_export_events_isolated_and_marked_demo(paths):
    import json
    from src.ui.diagnostics import save_event_log
    path = save_event_log(paths, [UiEvent(1, "stop", {"message":"模拟停止"})])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert path.is_relative_to(paths.logs_dir)
    assert data["demo"] is True
    assert data["events"][0]["kind"] == "stop"
