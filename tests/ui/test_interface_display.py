from src.ui.event_mapping import normalize_event, stop_reason


def test_event_wall_clock_and_stop_reason_text():
    e = normalize_event({"ts":"23:59:59.123","type":"lie_detector_resume","ok":False,"error":"lost focus"}, 10.)
    assert e.timestamp == 10.
    assert e.payload["ts"] == "23:59:59.123"
    assert "lost focus" in e.payload["message"]
    assert stop_reason("hp_below_threshold") == "血量过低"
    assert stop_reason("future_reason") == "future_reason"
