import time

from src.ui.workspace.records import WorkspaceDiagnostics
from tests.common.test_archive_review import make_archive


def wait(app, dialog):
    until = time.monotonic()+5
    while dialog.job and time.monotonic() < until:
        app.processEvents()
        time.sleep(.01)
    assert not dialog.job, dialog.status.text()


def test_history_load_context_and_close(app, paths, tmp_path):
    make_archive(tmp_path/'run_logs'/'one')
    page = WorkspaceDiagnostics(paths, log_directory=tmp_path/'logs')
    d = page.open_history()
    try:
        d.runs.setCurrentIndex(1)
        wait(app, d)
        assert d.report, d.status.text()
        assert d.report['metrics']['active_s'] == 389
        assert d.events.rowCount() == 6
        d.pin.click()
        assert d.baseline and not d.metrics.isColumnHidden(3)
        d.unpin.click()
        assert d.baseline is None
        d.events.selectRow(3)
        wait(app, d)
        assert d.samples.rowCount() == 3
        assert '3 条记录' in d.status.text()
        d.load_archive()
        d.cancel()
        assert not d.job and d.report is None
    finally:
        d.close()
        page.close()


def test_replay_panel_moves_between_local_frames(app, paths, tmp_path):
    from tests.common.test_visual_replay import make_frames
    make_frames(tmp_path)
    page = WorkspaceDiagnostics(paths, log_directory=tmp_path/'logs')
    d = page.open_history()
    try:
        panel = d.replay
        d.tabs.setCurrentWidget(panel)
        panel.open_source(tmp_path)
        wait(app, d)
        assert panel.count == 3 and panel.pixmap, d.status.text()
        panel.following.click()
        wait(app, d)
        assert panel.index == 1 and panel.pixmap.width() == 80
        panel.previous.click()
        wait(app, d)
        assert panel.index == 0
        panel.play.click()
        wait(app, d)
        assert panel.index == 1
        panel.pause()
        assert not panel.timer.isActive()
        panel.seek(2)
        wait(app, d)
        assert panel.index == 2
        panel.open_source(tmp_path/'missing.png')
        wait(app, d)
        assert '读取失败' in d.status.text() and not panel.pixmap
    finally:
        d.close()
        page.close()


def test_standalone_opens_selected_run_without_live_core(tmp_path):
    import os
    import subprocess
    import sys
    make_archive(tmp_path/'one')
    script = """
import sys
from PySide6.QtCore import QTimer
from src.ui.workspace.history import HistoryDialog, main
original = HistoryDialog.show
passed = []
def show(self):
    original(self)
    def check():
        if self.job:
            QTimer.singleShot(30, check)
            return
        passed.append(bool(self.report and self.report['metrics']['active_s'] == 389))
        self.close()
    QTimer.singleShot(30, check)
HistoryDialog.show = show
main([sys.argv[1]])
assert passed == [True]
assert 'src.core' not in sys.modules
"""
    subprocess.run([sys.executable, '-c', script, str(tmp_path/'one')], check=True, timeout=30,
                   env={**os.environ, 'QT_QPA_PLATFORM':'offscreen'})
