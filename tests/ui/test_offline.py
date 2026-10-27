import json
import time
import threading
from dataclasses import replace
import numpy as np
import pytest
from src.ui.demo import DemoBackend
from src.ui.offline import save_case, load_case
from src.ui.replay import ReplayBackend


def make_case(paths):
    b = DemoBackend()
    first = b.snapshot()
    b.set_scenario("running")
    last = b.snapshot()
    return save_case(paths, [(0, first), (1000, last)], b.config,
                     [{"at_ms": 500, "timestamp": 1, "kind": "test", "payload": {"message":"事件"}}])


def test_round_trip_pixels_and_replay_timing(paths):
    path = make_case(paths)
    now = [10.]
    replay = ReplayBackend(path, lambda: now[0])
    assert not replay.snapshot().combat["running"]
    assert replay.snapshot().frame.image.shape == (768, 1366, 3)
    replay.play()
    now[0] += .25
    replay.set_speed(2)
    now[0] += .25
    assert replay.position_ms == 750
    assert len(replay.drain_events(100)) == 1
    assert replay.drain_events(100) == []
    replay.pause()
    now[0] += 100
    assert replay.position_ms == 750
    replay.seek(1000)
    assert replay.snapshot().combat["running"]
    replay.play()  # end -> restart
    assert replay.position_ms == 0
    replay.seek(1000)
    value = replay.snapshot()
    value.system["allowed"] = False
    assert replay.snapshot().system["allowed"]
    with pytest.raises(RuntimeError):
        replay.start_combat("sweep", 1)
    with pytest.raises(RuntimeError):
        replay.set_allowed(True)
    replay.close()
    replay.play()
    assert not replay.playing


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


def test_replay_window_has_no_demo_control_side_effects(app, paths):
    from src.ui.window import M7Window
    replay = ReplayBackend(make_case(paths))
    window = M7Window(replay, paths)
    try:
        window.show()
        window.apply_snapshot(replay.snapshot())
        assert not window.allow_box.isEnabled()
        assert not window.start_btn.isEnabled()
        assert not window.settings.isEnabled()
        assert not window.diagnostics.m6_emit.isEnabled()
        window.controller.request_start("sweep")
        assert "只读" in window.controller.message
        window.replay_slider.setValue(1000)
        window._replay_seek()
        assert replay.snapshot().combat["running"]
        window.replay_play.click()
        window.replay_play.click()
        assert not replay.playing
    finally:
        window.close()
    assert not [t for t in threading.enumerate() if t.name.startswith("M7")]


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
    from src.ui.faults import FaultBackend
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
    from src.ui.faults import FaultBackend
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


def test_offline_suite_covers_strategies_and_m6(paths):
    from src.ui.offline_check import build_suite
    data = load_case(build_suite(paths))
    assert len(data["records"]) >= 22
    assert {r["snapshot"]["combat"]["strategy"] for r in data["records"]} == {"sweep","dynamic","three_anchor"}
    assert {e["payload"].get("state") for e in data["events"]} >= {"COUNTDOWN","ACTIVE","IDLE","DISCONNECTED"}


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

def test_resource_catalog_config_and_roundtrip(app, paths):
    from pathlib import Path
    from src.ui.resources import load_resources, validate_resources
    from src.ui.config_store import PreviewConfigStore
    from src.ui.window import M7Window
    resources = load_resources(Path(__file__).parents[2]/"src/ui/fixtures/resources-v1.json")
    store = PreviewConfigStore(paths, resources)
    config = store.load().values
    assert config["bot"]["map_id"] == "offline-lab"
    b = DemoBackend(config=config, resources=resources)
    snapshot = b.snapshot()
    assert snapshot.system["pose"]["platform"] == 10
    assert snapshot.frame is None  # Do not invent a map screenshot.
    exported = save_case(paths, [(0, snapshot)], config, resources=resources)
    replay = ReplayBackend(exported)
    assert replay.resources == resources
    window = M7Window(replay, paths)
    try:
        assert window.settings.map_box.currentData() == "offline-lab"
        assert window.settings.skill_box.currentData() == "sample-attack"
    finally:
        window.close()
    resources["maps"]["offline-lab"]["points"][0]["platform_id"] = 999
    with pytest.raises(ValueError, match="平台"):
        validate_resources(resources)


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


def test_cli_invalid_case_is_diagnostic_not_traceback(tmp_path):
    import subprocess
    import sys
    path = tmp_path / "bad.json"
    path.write_text("{}")
    result = subprocess.run([sys.executable, "-m", "src.ui.app", "--replay", str(path)], capture_output=True)
    assert result.returncode == 2
    assert b"Traceback" not in result.stderr

def test_long_history_layout_finishes_in_bounded_subprocess(tmp_path):
    import subprocess
    import sys
    script = """
import os,sys,time
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
from PySide6.QtWidgets import QApplication
from src.ui.icons import load_fonts
from src.ui.paths import PreviewPaths
from src.ui.window import M7Window
from src.ui.contracts import UiEvent
app=QApplication([]);load_fonts()
w=M7Window(None,PreviewPaths(Path(sys.argv[1])))
w.show()
w._events([UiEvent(time.time(),'long_event',{'message':'Long event text '*8}) for _ in range(15)])
for _ in range(40):
    app.processEvents()
    time.sleep(.002)
w.close()
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path/"preview")],
                            capture_output=True, timeout=8)
    assert result.returncode == 0, result.stderr
