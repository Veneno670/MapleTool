import pytest
from pathlib import Path
from PySide6.QtWidgets import QFileDialog
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from src.ui.workspace.window import WorkspaceWindow


@pytest.mark.parametrize('selection', ['', 'data/maps/103010000/map.json'])
def test_map_dialog_owned_by_real_host(app, paths, selection, monkeypatch):
    root=Path(__file__).resolve().parents[2]
    w=WorkspaceWindow(paths,root=root,map_path=root/'data/maps/106000130/map.json')
    w.show();w.nav.setCurrentRow(1);QTest.qWait(30)
    before=w.content_scroll.proxy.geometry()
    def choose(parent,*args,**kwargs):
        parent.winId()  # Windows native file dialogs obtain an owner HWND.
        assert not w.pages.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        assert not w.editor.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        assert parent is w, 'Native dialogs must not be parented to a graphics proxy widget'
        return (str(root/selection) if selection else '', '')
    monkeypatch.setattr(QFileDialog,'getOpenFileName',choose)
    try:
        w.editor.open_map();app.processEvents()
        assert w.content_scroll.proxy.geometry()==before
        assert w.editor.canvas.isVisible()
        assert str(w.editor.bundle.graph.map_id)==('103010000' if selection else '106000130')
        w.editor.open_render()
    finally:w.close()
