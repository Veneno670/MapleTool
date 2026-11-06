import pytest
from PySide6.QtTest import QTest
from src.ui.workspace.window import WorkspaceWindow
from src.ui.core_adapter import CoreBackend
from tests.ui.test_live_host import LiveCore


@pytest.mark.parametrize("size", [(1280,800),(1100,700)])
def test_overview_route_popup_stays_inside_design_view(app, paths, tmp_path, size):
    w=WorkspaceWindow(paths,root=tmp_path)
    w.resize(*size); w.show(); QTest.qWait(30)
    w.routes.clear(); w.routes.addItems(['全图巡逻','多多平台巡逻','另一条路线'])
    w.routes.showPopup(); app.processEvents()
    from PySide6.QtCore import QPoint, Qt
    popup=w.routes.view().window()
    try:
        assert popup.isVisible()
        assert popup.windowFlags() & Qt.WindowType.BypassGraphicsProxyWidget
        assert popup.geometry().bottom()<w.routes.mapToGlobal(QPoint(0,0)).y()
        QTest.keyClick(w.routes.view(), Qt.Key.Key_Down)
        QTest.keyClick(w.routes.view(), Qt.Key.Key_Return)
        assert w.routes.currentIndex()==1
        assert not popup.isVisible()
    finally:
        w.routes.hidePopup(); w.close()


def test_live_preview_polling_defaults_to_15fps(app, paths, tmp_path):
    # 10-31 用户：预览 30 帧没有任何作用，只用于看画面，改成 15 帧
    backend=CoreBackend(LiveCore(),commands_enabled=True,clock=lambda:100.1)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    try:
        assert w.live_binding.frame_poller.timer.interval() == 67
        assert w.live_binding.frame_poller.collect_timer.interval() <= 8
    finally:
        w.close(); backend.close()
