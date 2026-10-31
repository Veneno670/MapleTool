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


@pytest.mark.parametrize('size', [(1280,800),(1100,700)])
def test_raw_events_dialog_does_not_embed_or_disrupt_scaled_workspace(app, paths, tmp_path, size):
    import json
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QDialog, QPlainTextEdit
    record={'id':'raw-dialog-check','started_at':'2026-10-14T15:00:00Z',
            'kind':'测谎事件','character':'林皇','map_id':'103010000',
            'events':[{'timestamp':'2026-10-14T15:00:01Z','message':'触发测谎'}]}
    w=WorkspaceWindow(paths,root=tmp_path,record_provider=lambda:[record])
    w.resize(*size); w.show(); w.nav.setCurrentRow(4)
    w.tools.open_btn.click(); w.tools.records_table.selectRow(0)
    QTest.qWait(30)
    viewport=w.content_scroll
    before=(w.pages.geometry(),viewport.sceneRect(),viewport.transform(),len(viewport.scene().items()))
    observed=[]

    def inspect_and_close():
        dlg=next((d for d in w.tools.findChildren(QDialog) if d.isVisible()),None)
        if dlg is None:
            return
        view=dlg.findChild(QPlainTextEdit)
        observed.append((dlg.graphicsProxyWidget(),bool(dlg.windowFlags() & Qt.WindowType.BypassGraphicsProxyWidget),
                         view.isReadOnly(),json.loads(view.toPlainText()),
                         (w.pages.geometry(),viewport.sceneRect(),viewport.transform(),len(viewport.scene().items()))))
        dlg.accept()

    try:
        for _ in range(3):
            QTimer.singleShot(30,inspect_and_close)
            w.tools.raw_btn.click()
            QTest.qWait(30)
            assert observed[-1] == (None,True,True,record,before)
            assert (w.pages.geometry(),viewport.sceneRect(),viewport.transform(),len(viewport.scene().items())) == before
            assert not w.tools.findChildren(QDialog)
        assert w.tools.records_table.isVisible() and w.tools.raw_btn.isVisible()
        w.tools.search.setText('不存在')
        assert w.tools.records_table.rowCount()==0 and not w.tools.raw_btn.isEnabled()
        w.tools.search.clear()
        assert w.tools.records_table.rowCount()==1
    finally:
        w.close()
