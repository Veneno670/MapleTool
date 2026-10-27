import threading
import time
from src.ui.demo import DemoBackend
from src.ui.paths import PreviewPaths
from src.ui.window import M7Window


def settle(app, predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def test_complete_preview_journey_and_config_reopen(app, paths):
    w = M7Window(None, paths)
    try:
        w.show()
        settle(app, lambda: w.latest is not None)
        w.allow_box.click()
        settle(app, lambda: w.latest.system["allowed"])
        now = [0.]
        w.controller.clock = lambda: now[0]
        w.start_btn.click()
        assert w.controller.state == "countdown"
        now[0] = 3
        settle(app, lambda: w.backend.snapshot().combat["running"])
        w.apply_snapshot(w.backend.snapshot())
        w.stop_btn.click()
        assert not w.backend.snapshot().combat["running"]
        w.nav.setCurrentRow(3)
        w.settings.skill_box.setCurrentIndex(w.settings.skill_box.findData("arrow"))
        w.settings.save_btn.click()
        assert "重启" in w.settings.message.text()
        assert w.backend.config["combat"]["skill"] == "thunderbolt"
        for index in range(5):
            w.nav.setCurrentRow(index)
            app.processEvents()
            assert w.emergency_btn.isVisible()
    finally:
        w.close()
    reopened = M7Window(None, paths)
    try:
        assert reopened.backend.config["combat"]["skill"] == "arrow"
    finally:
        reopened.close()
    assert not [t for t in threading.enumerate() if t.name.startswith("M7")]


def test_emergency_is_available_on_every_page(app, paths):
    backend = DemoBackend("running")
    window = M7Window(backend, paths)
    try:
        window.show()
        for index in range(5):
            backend.set_scenario("running")
            window.apply_snapshot(backend.snapshot())
            window.nav.setCurrentRow(index)
            app.processEvents()
            assert window.emergency_btn.isVisible()
            window.emergency_btn.click()
            assert not backend.snapshot().system["allowed"]
            assert not backend.snapshot().combat["running"]
        window.close()
        assert window.controller.state == "closed"
        assert window.poller.closed
    finally:
        window.close()


def test_slow_sample_event_flood_recording_close(app, paths):
    entered, release = threading.Event(), threading.Event()
    class Slow(DemoBackend):
        def snapshot(self):
            entered.set()
            release.wait(2)
            return super().snapshot()
    b = Slow()
    w = M7Window(b, paths)
    try:
        assert entered.wait(1)
        for _ in range(2100):
            b.set_allowed(True)
        assert b.dropped_events > 0
        w.recorder.start(10)
        # Close waits for our bounded background operation to finish.
        timer = threading.Timer(.03, release.set)
        timer.start()
        w.close()
        timer.join()
        assert not w.recorder.running
        assert not w.poller.timer.isActive()
        assert not b.snapshot().combat["running"]
        assert not [t for t in threading.enumerate() if t.name.startswith("M7")]
    finally:
        release.set()
        w.close()


def test_inflight_snapshot_cannot_revert_control_after_stop(app):
    from src.ui.polling import SnapshotPoller
    entered, release = threading.Event(), threading.Event()
    class Stale(DemoBackend):
        def snapshot(self):
            value = super().snapshot()
            entered.set()
            release.wait(2)
            return value
    b = Stale("running")
    p = SnapshotPoller(b)
    seen = []
    p.updated.connect(seen.append)
    try:
        p.request()
        assert entered.wait(1)
        b.emergency_stop("test")
        p.invalidate()
        release.set()
        settle(app, lambda: p._future.done())
        p.collect()
        assert seen == []
        p.request()
        settle(app, lambda: p._future.done())
        p.collect()
        assert len(seen) == 1
        assert not seen[0].system["allowed"]
        assert not seen[0].combat["running"]
    finally:
        release.set()
        p.close()
