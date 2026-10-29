from dataclasses import replace
import pytest


def test_route_indexes_and_unknowns():
    from src.ui.route_view import route_view
    c = {"strategy": "sweep", "sweep": {
        "points": [{"platform_id": 1, "x": -600}],
        "tower": [{"platform_id": 4, "x": -300}],
        "phase": "tower", "index": 0, "tower_index": 0, "skipped": 2}}
    assert route_view(c)["next"]["platform_id"] == 4
    c["sweep"]["tower_index"] = 9
    assert route_view(c)["next"] is None
    assert route_view({})["main"] == []
    with pytest.raises(ValueError):
        route_view({"strategy": "sweep", "sweep": {"points": "bad"}})


def test_map_renders_world_position_and_hides_stale(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.map_panel import MapPanel
    backend = DemoBackend()
    panel = MapPanel()
    s = backend.snapshot()
    panel.set_snapshot(s)
    markers = [i for i in panel.canvas.scene().items() if i.data(0) == "player"]
    assert len(markers) == 1
    assert markers[0].pos().x() == pytest.approx(-600, abs=2)
    assert markers[0].pos().y() == 600
    panel.canvas.scale(2, 2)
    assert markers[0].pos().y() == 600
    backend.set_scenario("stale")
    panel.set_snapshot(backend.snapshot())
    assert not [i for i in panel.canvas.scene().items() if i.data(0) == "player"]
    panel.set_snapshot(replace(s, topology={}))
    assert "暂无" in panel.info.text()
    panel.close()

