import threading
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtTest import QTest

from src.ui.core_adapter import CoreBackend
from tests.ui.test_core_adapter import CoreDouble


def test_raw_frame_does_not_read_perception_and_reuses_duplicate():
    core = CoreDouble()
    packet = SimpleNamespace(frame_id=90, timestamp=100., backend='wgc',
                             image=np.zeros((20, 30, 3), np.uint8))
    core.capture = SimpleNamespace(get_frame=lambda: packet)
    core.perception = None
    backend = CoreBackend(core)
    try:
        first = backend.preview_frame()
        assert first.frame_id == 90 and first.overlay is None
        assert backend.preview_frame() is first
        packet.image[:] = 255
        assert first.image.max() == 0
        core.capture.get_frame = lambda: None
        assert backend.preview_frame() is None
    finally:
        backend.close()
    with pytest.raises(RuntimeError):
        backend.preview_frame()


def test_frame_poller_accepts_every_performance_tier(app):
    """2~5 档的预览帧率（12、10、6、4）曾被 15/30/60 的限制拒绝，选了这些档位主界面打不开。"""
    from src.common.performance import tier_table
    from src.ui.polling import FramePoller
    for tier in tier_table({}):
        fps = tier['rates'][-1]
        poller = FramePoller(lambda: None, fps=fps)
        try:
            assert poller.timer.interval() == round(1000/fps)
        finally:
            poller.close()
    for bad in (0, -5, 61, True, '15', None):
        with pytest.raises(ValueError):
            FramePoller(lambda: None, fps=bad)


def test_frame_poller_discards_pending_frame_on_pause(app):
    from src.ui.polling import FramePoller
    entered, release = threading.Event(), threading.Event()

    def read():
        entered.set()
        assert release.wait(2)
        return 'old frame'

    poller = FramePoller(read)
    received = []
    poller.updated.connect(received.append)
    try:
        poller.resume()
        assert entered.wait(1)
        poller.pause()
        release.set()
        QTest.qWait(60)
        poller.collect()
        assert not received
    finally:
        release.set()
        poller.close()


def test_new_raw_frames_continue_while_status_is_blocked(app, paths, tmp_path):
    from src.ui.workspace.window import WorkspaceWindow
    from tests.ui.test_live_host import LiveCore
    core = LiveCore()
    packet = SimpleNamespace(frame_id=90, timestamp=100., backend='wgc',
                             image=np.zeros((20, 30, 3), np.uint8))
    core.capture = SimpleNamespace(get_frame=lambda: packet)
    backend = CoreBackend(core, commands_enabled=True, clock=lambda:100.1)
    w = WorkspaceWindow(paths, root=tmp_path, backend=backend, startup={})
    release = threading.Event()
    try:
        w.show()
        w.connect_btn.click()
        QTest.qWait(250)
        assert w.connected and not w.overlay.isChecked()
        assert w.preview.frame.frame_id == 90
        original = core.status

        def blocked():
            release.wait(2)
            return original()

        core.status = blocked
        packet.frame_id = 91
        packet.timestamp = 100.05
        QTest.qWait(160)
        assert w.preview.frame.frame_id == 91
        assert w.preview.frame.overlay is None
        w.overlay.setChecked(True)
        QTest.qWait(150)  # 标注图由独立拉取送来（状态快照不再附带标注图）
        assert w.preview.frame.frame_id == 7
        assert w.preview.frame.overlay_frame_id == 7
        w.overlay.setChecked(False)
        QTest.qWait(100)
        assert w.preview.frame.frame_id == 91
        w.disconnect_btn.click()
        QTest.qWait(80)
        assert w.preview.frame is None and not w.connected
    finally:
        release.set()
        w.close()
        backend.close()


def test_preview_counts_painted_new_frames_not_duplicate_updates(app):
    from src.ui.preview import PreviewPanel
    from src.ui.contracts import FrameView
    now = [10.]
    panel = PreviewPanel(clock=lambda: now[0])
    try:
        panel.show()
        frame = FrameView(1, 9.99, np.zeros((10, 20, 3), np.uint8))
        panel.set_frame(frame, False)
        app.processEvents()
        converted = panel.canvas.image.cacheKey()
        for _ in range(5):
            panel.set_frame(FrameView(1, 9.99, frame.image), False)
            panel.canvas.repaint()
            app.processEvents()
        assert panel.canvas.image.cacheKey() == converted
        now[0] = 11.
        assert panel.metrics()['fps'] == 1
        assert panel.metrics()['latency_ms'] == pytest.approx(10)
        now[0] = 12.
        assert panel.metrics()['fps'] == 0
        panel.set_frame(None, True)
        assert panel.metrics()['latency_ms'] is None
    finally:
        panel.close()


def test_annotated_frame_keeps_binding_and_rejects_stale_or_mismatched_sample():
    core = CoreDouble()
    now = [100.1]
    backend = CoreBackend(core, clock=lambda: now[0])
    try:
        sample = core.perception.latest
        frame = backend.annotated_frame()
        assert frame.frame_id == frame.overlay_frame_id == 7
        assert backend.annotated_frame() is frame
        assert sample.overlays == 1
        sample.data['frame_id'] = 8
        with pytest.raises(ValueError, match='同一帧'):
            backend.annotated_frame()
        sample.data['frame_id'] = 7
        sample.data['stale'] = True
        assert backend.annotated_frame() is None
        # A stale perception sample never prevents a new raw capture.
        assert backend.preview_frame().frame_id == 7
    finally:
        backend.close()


def test_frame_poller_has_one_inflight_request_and_close_drops_result(app):
    from src.ui.polling import FramePoller
    entered, release = threading.Event(), threading.Event()
    calls, received = [], []

    def read():
        calls.append(1)
        entered.set()
        release.wait(2)
        return 'late'

    poller = FramePoller(read, fps=60)
    poller.updated.connect(received.append)
    try:
        poller.resume()
        assert entered.wait(1)
        for _ in range(20):
            poller.request()
        assert len(calls) == 1
        poller.close()
        release.set()
        QTest.qWait(30)
        poller.collect()
        assert not received
    finally:
        release.set()
        poller.close()


def test_hiding_live_frames_pauses_frame_pulls(app, paths, tmp_path):
    from src.ui.workspace.window import WorkspaceWindow
    from tests.ui.test_live_host import LiveCore
    core = LiveCore()
    packet = SimpleNamespace(frame_id=90, timestamp=100., backend='wgc',
                             image=np.zeros((20, 30, 3), np.uint8))
    reads = []
    core.capture = SimpleNamespace(get_frame=lambda: reads.append(1) or packet)
    backend = CoreBackend(core, commands_enabled=True, clock=lambda: 100.1)
    w = WorkspaceWindow(paths, root=tmp_path, backend=backend, startup={})
    try:
        assert backend.snapshot_overlay is False
        w.show(); w.connect_btn.click(); QTest.qWait(250)
        poller = w.live_binding.frame_poller
        assert w.connected and poller.active and w.preview.frame is not None
        w.hide_frames.setChecked(True); QTest.qWait(150)
        assert not w.frames.isVisible() and w.hidden_frames.isVisible() and not w.overlay.isEnabled()
        assert not poller.active and w.preview.frame is None
        before = len(reads); QTest.qWait(250)
        assert len(reads) - before <= 3  # 只剩 10Hz 状态快照的连接检查，不再按 15 FPS 拉画面
        w.hide_frames.setChecked(False); QTest.qWait(250)
        assert poller.active and w.preview.frame.frame_id == 90
    finally:
        w.close(); backend.close()


def test_live_snapshot_poller_avoids_high_freq_polling_and_slows_during_lie_detector(app, paths, tmp_path):
    from src.ui.workspace.live import WorkspaceLive
    from src.ui.workspace.window import WorkspaceWindow
    from tests.ui.test_live_host import LiveCore
    core = LiveCore()
    backend = CoreBackend(core, commands_enabled=True, clock=lambda: 100.1)
    w = WorkspaceWindow(paths, root=tmp_path, backend=backend, startup={})
    try:
        live = w.live_binding
        assert live.poller.timer.interval() == WorkspaceLive.SNAPSHOT_INTERVAL_MS
        assert live.poller.collect_timer.interval() >= 200
        snap = backend.snapshot()
        snap.system['anticheat'] = {'enabled': True, 'state': 'ACTIVE', 'resume': {'pending': False}}
        live.observe(snap)
        assert live.poller.timer.interval() == WorkspaceLive.SNAPSHOT_LIE_INTERVAL_MS
        snap.system['anticheat'] = {'enabled': True, 'state': 'IDLE', 'resume': {'pending': False}}
        live.observe(snap)
        assert live.poller.timer.interval() == WorkspaceLive.SNAPSHOT_INTERVAL_MS
    finally:
        w.close(); backend.close()
