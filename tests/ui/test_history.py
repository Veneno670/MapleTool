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
