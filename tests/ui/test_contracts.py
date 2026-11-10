import json
from pathlib import Path
import pytest
from src.ui.route_view import route_view


def test_versioned_offline_status_sample():
    fixture = json.loads(Path(__file__).with_name("fixtures").joinpath("status-v1.json").read_text())
    assert fixture["version"] == 1
    value = route_view(fixture["combat"])
    assert value["next"] == {"platform_id": 2, "x": 400}
    assert value["phase"] == "main"
    missing = dict(fixture["combat"])
    missing["sweep"] = {"points": [], "tower": []}
    assert route_view(missing)["next"] is None


def test_changed_route_field_type_is_explicit_error():
    with pytest.raises(ValueError):
        route_view({"strategy":"sweep", "sweep":{"points":"incompatible"}})


def test_route_indexes_and_unknowns():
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
