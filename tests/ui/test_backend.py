import threading
import time
import pytest


def test_scenarios_and_snapshot_isolation():
    from tests.ui.fakes.demo import DemoBackend
    b = DemoBackend()
    for scenario in ("no_window", "idle", "running", "focus_lost", "stale", "error"):
        b.set_scenario(scenario)
        s = b.snapshot()
        assert s.system["demo"] is True
        if scenario == "no_window":
            assert s.system["window"] is None
        if scenario == "focus_lost":
            assert s.system["foreground"] is False
        if scenario == "stale":
            assert s.perception["stale"] is True
    s.system["allowed"] = True
    assert b.snapshot().system["allowed"] is False
    with pytest.raises(ValueError):
        b.set_scenario("live")
    b.close()


def test_backend_cancel_and_close_prevent_start():
    from tests.ui.fakes.demo import DemoBackend
    b = DemoBackend()
    b.set_allowed(True)
    b.cancel_start(1)
    with pytest.raises(RuntimeError):
        b.start_combat("sweep", 1)
    b.start_combat("sweep", 2)
    assert b.snapshot().combat["running"]
    b.emergency_stop("test")
    assert not b.snapshot().combat["running"]
    assert not b.snapshot().system["allowed"]
    b.close()
    with pytest.raises(RuntimeError):
        b.start_combat("sweep", 3)


def test_missing_stats_not_fabricated():
    from tests.ui.fakes.demo import DemoBackend
    assert DemoBackend("no_window").snapshot().combat["stats"] is None


def test_poller_does_not_overlap(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.polling import SnapshotPoller
    release = threading.Event()
    entered = threading.Event()
    class Slow(DemoBackend):
        calls = 0
        def snapshot(self):
            self.calls += 1
            entered.set()
            release.wait(2)
            return super().snapshot()
    b = Slow()
    p = SnapshotPoller(b)
    p.request()
    assert entered.wait(1)
    for _ in range(5):
        p.request()
    assert b.calls == 1
    release.set()
    p.close()
    p.collect()
    assert p.closed

