import threading
import time
from tests.ui.fakes.demo import DemoBackend


def settle(app, predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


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
