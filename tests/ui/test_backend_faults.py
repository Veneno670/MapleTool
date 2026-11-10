import time
import numpy as np
import pytest
from tests.ui.fakes.demo import DemoBackend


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


def test_same_frame_id_with_new_timestamp_is_redrawn(app):
    from src.ui.preview import PreviewPanel
    from src.ui.contracts import FrameView
    preview = PreviewPanel()
    preview.show()
    app.processEvents()
    preview.set_frame(FrameView(1, 1, np.zeros((2,2,3), np.uint8)), False)
    preview.set_frame(FrameView(1, 2, np.full((2,2,3), 255, np.uint8)), False)
    assert preview.canvas.image.pixelColor(0,0).red() == 255
    preview.close()
