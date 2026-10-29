import json
import time
from dataclasses import replace
import numpy as np
import pytest
from tests.ui.fakes.demo import DemoBackend
from src.ui.offline import save_case, load_case


def make_case(paths):
    b = DemoBackend()
    first = b.snapshot()
    b.set_scenario("running")
    last = b.snapshot()
    return save_case(paths, [(0, first), (1000, last)], b.config,
                     [{"at_ms": 500, "timestamp": 1, "kind": "test", "payload": {"message":"事件"}}])


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(version=999),
    lambda d: d.update(demo=False),
    lambda d: d["records"][0].update(at_ms=1),
    lambda d: d["records"][1].update(at_ms=0),
    lambda d: d["records"][0]["snapshot"].update(system=[]),
    lambda d: d["records"][0]["snapshot"]["system"].update(allowed="yes"),
    lambda d: d["records"][0]["snapshot"]["combat"].update(last_tick_ms="fast"),
    lambda d: d["records"][0]["snapshot"]["combat"].update(stats=[]),
    lambda d: d["records"][0]["snapshot"]["topology"]["platforms"][0].update(segments=[]),
    lambda d: d["records"][0]["snapshot"]["frame"].update(image="../outside.png"),
    lambda d: d["records"][0]["snapshot"]["frame"].update(overlay_frame_id=999),
    lambda d: d["events"][0].update(at_ms=2000),
    lambda d: d["events"][0].update(timestamp=float("nan")),
    lambda d: d["events"][0].update(payload=[]),
])
def test_corrupt_packets_are_rejected(paths, mutation):
    path = make_case(paths)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutation(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_case(path)


def test_config_cooperating_writer_lock(paths):
    from src.ui.config_store import PreviewConfigStore, ConfigConflictError
    store = PreviewConfigStore(paths)
    loaded = store.load()
    lease = store.path.with_suffix(".write-lock")
    lease.mkdir()
    try:
        with pytest.raises(ConfigConflictError, match="其他"):
            store.save({"combat":{"skill":"arrow"}}, loaded.revision)
        assert store.load().values == loaded.values
    finally:
        lease.rmdir()
    store.save({"combat":{"skill":"arrow"}}, loaded.revision)
    assert not lease.exists()


def test_sample_watchdog_releases_cooperative_backend(app):
    from tests.ui.fakes.faults import FaultBackend
    from src.ui.polling import SnapshotPoller
    now = [0.]
    b = FaultBackend(sample_delay_s=10)
    p = SnapshotPoller(b, timeout_s=1, clock=lambda: now[0])
    failures = []
    p.failed.connect(failures.append)
    started = time.monotonic()
    try:
        p.request()
        now[0] = 2
        p.collect()
        assert failures == ["状态采样超时；旧数据已失效"]
    finally:
        p.close()
        b.close()
    assert time.monotonic() - started < 1


def test_prepare_timeout_cancels_side_effect_and_thread(app):
    from tests.ui.fakes.faults import FaultBackend
    from src.ui.controller import SessionController
    now = [0.]
    b = FaultBackend(prepare_delay_s=10)
    b.set_allowed(True)
    c = SessionController(b, lambda: now[0], prepare_timeout_s=1)
    try:
        c.request_start("sweep")
        now[0] = 3
        c.tick()
        now[0] = 5
        c.tick()
        assert c.state == "idle"
        assert "超时" in c.message
        c.close()
        assert not b.snapshot().combat["running"]
    finally:
        c.close()
        b.close()


@pytest.mark.parametrize("state", ["countdown", "active", "disconnected"])
def test_m6_interlock_requires_manual_restart(state):
    b = DemoBackend()
    b.set_allowed(True)
    b.start_combat("sweep", 1)
    b.simulate_m6(state)
    assert not b.snapshot().combat["running"]
    with pytest.raises(RuntimeError, match="M6"):
        b.start_combat("sweep", 2)
    b.simulate_m6("idle")
    assert not b.snapshot().combat["running"]
    b.start_combat("sweep", 3)
    assert b.snapshot().combat["running"]
    b.close()


def test_map_bad_payload_and_same_id_new_frame(app):
    from src.ui.map_panel import MapPanel
    from src.ui.preview import PreviewPanel
    from src.ui.contracts import FrameView
    panel = MapPanel()
    value = DemoBackend().snapshot()
    panel.set_snapshot(replace(value, topology={"platforms":[{"id":1,"segments":[]}]}))
    assert "异常" in panel.info.text()
    preview = PreviewPanel()
    preview.show()
    app.processEvents()
    preview.set_frame(FrameView(1, 1, np.zeros((2,2,3), np.uint8)), False)
    preview.set_frame(FrameView(1, 2, np.full((2,2,3), 255, np.uint8)), False)
    assert preview.canvas.image.pixelColor(0,0).red() == 255
    preview.close()
    panel.close()

def test_readonly_config_does_not_touch_existing_file(paths):
    from src.ui.config_store import PreviewConfigStore, defaults, ConfigValidationError
    store = PreviewConfigStore(paths)
    before = store.load()
    raw = store.path.read_bytes()
    other = defaults()
    other["combat"]["skill"] = "arrow"
    replay = PreviewConfigStore(paths, read_only_config=other)
    assert replay.load().values["combat"]["skill"] == "arrow"
    with pytest.raises(ConfigValidationError):
        replay.save({}, replay.load().revision)
    assert store.path.read_bytes() == raw


