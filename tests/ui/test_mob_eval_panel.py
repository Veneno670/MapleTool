import json
import shutil
import time
from urllib.request import urlopen

import pytest
from PySide6.QtTest import QTest

from src.common.config import ROOT
from src.ui.workspace.mob_eval_panel import MobEvalPanel, dataset_stats, free_port


def make_dataset(root, reviewed=False):
    frames = root/'frames'
    frames.mkdir(parents=True)
    shutil.copyfile(ROOT/'tests/fixtures/m4-tree-parts.png', frames/'tree.png')
    (frames/'tree.json').write_text(json.dumps({
        'name': 'tree', 'source': 'fixture', 'map_id': 'm4', 'mob_ids': ['0130100'], 'reviewed': reviewed,
        'tags': [], 'labels': [], 'hints': []}), encoding='utf-8')


def wait_until(predicate, timeout=30.):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        QTest.qWait(50)
    return predicate()


def test_stats_count_reviewed_and_pending_live_frames(tmp_path):
    make_dataset(tmp_path/'ds', reviewed=True)
    live = tmp_path/'mob_eval'
    live.mkdir()
    (live/'a.png').write_bytes(b'x')
    (live/'tree.png').write_bytes(b'x')          # 不同名：mob_eval-tree 不在评测集
    assert dataset_stats(tmp_path/'ds', live) == {'total': 1, 'reviewed': 1, 'maps': 1, 'pending': 2}
    assert dataset_stats(tmp_path/'none', tmp_path/'none') == {'total': 0, 'reviewed': 0, 'maps': 0, 'pending': 0}


def test_start_refuses_empty_dataset(app, tmp_path):
    panel = MobEvalPanel(dataset_root=tmp_path/'ds', live=tmp_path/'live', open_url=lambda url: None)
    panel.start_server()
    assert panel.server is None and '先点“导入新素材”' in panel.log.toPlainText()
    assert panel.start_btn.isEnabled() and not panel.stop_btn.isEnabled()


def test_server_starts_serves_and_stops(app, tmp_path):
    make_dataset(tmp_path/'ds')
    opened = []
    panel = MobEvalPanel(dataset_root=tmp_path/'ds', live=tmp_path/'live', open_url=opened.append)
    panel.start_server()
    try:
        assert wait_until(lambda: panel.url), panel.log.toPlainText()
        assert opened == [panel.url]                           # 启动后自动打开一次浏览器
        assert panel.server_state.text() == '运行中 · ' + panel.url
        assert not panel.start_btn.isEnabled() and panel.stop_btn.isEnabled() and panel.browser_btn.isEnabled()
        with urlopen(panel.url + '/api/frames', timeout=5) as response:
            assert [f['name'] for f in json.loads(response.read())['frames']] == ['tree']
        panel.open_browser()
        assert len(opened) == 2
    finally:
        url = panel.url
        panel.stop_server()
    assert panel.server is None and panel.server_state.text() == '已停止'
    assert panel.start_btn.isEnabled() and not panel.browser_btn.isEnabled()
    with pytest.raises(OSError):
        urlopen(url + '/api/frames', timeout=2)


def test_evaluate_job_reports_no_reviewed_frames(app, tmp_path):
    make_dataset(tmp_path/'ds')
    panel = MobEvalPanel(dataset_root=tmp_path/'ds', live=tmp_path/'live', open_url=lambda url: None)
    panel.eval_btn.click()
    assert panel.cancel_btn.isEnabled() and not panel.import_btn.isEnabled()
    assert wait_until(lambda: panel.job is None, 60), panel.log.toPlainText()
    text = panel.log.toPlainText()
    assert '没有可评的帧' in text and '运行评测结束（1）' in text
    assert panel.import_btn.isEnabled() and not panel.cancel_btn.isEnabled()


def test_shutdown_stops_server(app, tmp_path):
    make_dataset(tmp_path/'ds')
    panel = MobEvalPanel(dataset_root=tmp_path/'ds', live=tmp_path/'live', open_url=lambda url: None)
    panel.start_server()
    assert wait_until(lambda: panel.url), panel.log.toPlainText()
    panel.shutdown()
    assert panel.server is None


def test_free_port_prefers_default_then_auto():
    import socket
    with socket.socket() as busy:
        busy.bind(('127.0.0.1', 0))
        busy.listen()
        assert free_port(busy.getsockname()[1]) == 0


def test_tools_page_opens_mob_eval_card(app, paths):
    from src.ui.workspace.records import WorkspaceTools
    w = WorkspaceTools(paths, lambda: [])
    w.mob_eval_btn.click()
    assert w.stack.currentWidget() is w.mob_eval
    w.stack.setCurrentIndex(0)
    w.open_records()
    assert w.stack.currentIndex() == 1
    w.shutdown()
