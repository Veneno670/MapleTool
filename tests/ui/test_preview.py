import numpy as np
import pytest


def test_frame_rejects_mismatched_overlay_and_copies():
    from src.ui.contracts import FrameView
    pixels = np.zeros((40, 80, 3), np.uint8)
    with pytest.raises(ValueError):
        FrameView(1, 0, pixels, pixels, 2)
    frame = FrameView(1, 0, pixels, pixels + 1, 1)
    pixels[:] = 255
    assert frame.image.max() == 0
    assert frame.overlay.min() == 1
    assert not frame.image.flags.writeable


def test_preview_hidden_missing_stale_and_aspect(app):
    from src.ui.preview import PreviewPanel
    from src.ui.contracts import FrameView
    panel = PreviewPanel()
    frame = FrameView(7, 1., np.zeros((768, 1366, 3), np.uint8))
    panel.set_frame(frame, False)
    assert panel.canvas.image.isNull()
    panel.resize(900, 600)
    panel.show()
    app.processEvents()
    assert not panel.canvas.image.isNull()
    rect = panel.canvas.image_rect()
    assert rect.width() / rect.height() == pytest.approx(1366/768, abs=.01)
    panel.set_frame(frame, True)
    assert "过期" in panel.info.text()
    panel.set_frame(None, False)
    assert panel.canvas.image.isNull()
    assert "暂无" in panel.info.text()
    panel.close()


def test_demo_generates_corresponding_frame():
    from tests.ui.fakes.demo import DemoBackend
    b = DemoBackend()
    snapshot = b.snapshot()
    assert snapshot.frame is not None
    assert snapshot.frame.image.shape == (768, 1366, 3)
    assert snapshot.frame.overlay_frame_id == snapshot.frame.frame_id
    b.set_scenario("no_window")
    assert b.snapshot().frame is None

