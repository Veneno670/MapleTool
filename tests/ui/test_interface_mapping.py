import pytest
from src.ui.interface_mapping import normalize_snapshot, capabilities

def test_nested_status_and_unknown_resume():
    s = normalize_snapshot({"admin": False, "allowed": True, "window": {"foreground": True, "client_size_ok": False}, "anticheat": {"state": "IDLE"}}, {"action_running": True, "hp": None}, {"stale": False}, {}, timestamp=1)
    assert s.system["foreground"] is True
    assert s.system["navigation_ready"] is False
    assert s.system["admin"] is False
    assert "resume" not in s.system["anticheat"]
    assert s.combat["hp"] is None

def test_snapshot_copies_input_and_rejects_bad_resume():
    raw = {"anticheat": {"state": "FUTURE", "resume": {"pending": True, "in_s": 2, "strategy": "sweep"}}}
    s = normalize_snapshot(raw, {}, {}, {}, timestamp=1)
    raw["anticheat"]["resume"]["in_s"] = -1
    assert s.system["anticheat"]["resume"]["in_s"] == 2
    with pytest.raises(ValueError):
        normalize_snapshot(raw, {}, {}, {}, timestamp=1)
    raw["anticheat"]["resume"]["in_s"] = True
    with pytest.raises(ValueError):
        normalize_snapshot(raw, {}, {}, {}, timestamp=1)

def test_capabilities_do_not_claim_production_available():
    assert capabilities()["cancel_auto_resume"] == "simulated"
    assert capabilities()["reconnect"] == "unavailable"
    assert capabilities(True)["cancel_auto_resume"] == "read_only"


@pytest.mark.parametrize("ac", [{"mouse":"bad"},{"error":7},{"mouse":{"moves":-1}},{"state":[]},{"resume":{"pending":"yes"}},{"target":[float("nan"),2]}])
def test_bad_anticheat_payload_rejected_before_view(ac):
    with pytest.raises(ValueError):
        normalize_snapshot({"anticheat":ac}, {}, {}, {}, timestamp=1)
