import numpy as np
from src.ui.chat_monitor import white_text_image, new_lines, append_records


def test_white_filter():
    pixels = np.array([[[255,255,255],[0,255,255],[200,130,200],[30,30,30]]], dtype=np.uint8)
    assert white_text_image(pixels).tolist() == [[0,255,255,255]]


def test_scroll_overlap_and_repeated_messages():
    assert new_lines(['a','b'], ['a','b']) == []
    assert new_lines(['a','b'], ['b','c']) == ['c']
    assert new_lines(['a','b'], ['b','b']) == ['b']
    assert new_lines([], ['a']) == ['a']


def test_persistence(tmp_path):
    import json
    rows = append_records(tmp_path, ['你好'], '2026-10-22T12:00:00+08:00')
    data = [json.loads(line) for line in (tmp_path/'2026-10-22.jsonl').read_text(encoding='utf-8').splitlines()]
    assert data == rows
    assert data[0]['text'] == '你好'


def test_white_badge_background_is_not_text():
    image = np.zeros((20,50,3), dtype=np.uint8)
    image[4:16,5:39] = 255
    assert (white_text_image(image) == 255).all()

def test_game_selection_pins_window_and_uses_native_dialog(app, paths, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from src.ui.workspace.window import WorkspaceWindow
    import src.ui.chat_monitor_ui as ui
    window = WorkspaceWindow(paths, root=tmp_path)
    window.tools.open_chat()
    monitor = window.tools.chat_monitor
    stopped = []
    class Capture:
        hwnd = 123
        size = (200,100)
        def frame(self): return np.zeros((100,200,3),dtype=np.uint8)
        def stop(self): stopped.append(True)
    monkeypatch.setattr(ui, 'GameChatCapture', Capture)
    def select(dialog):
        assert dialog.parentWidget() is window
        assert dialog.graphicsProxyWidget() is None
        dialog.findChild(ui.CaptureView).selected.emit((10,20,100,40))
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog, 'exec', select)
    monitor.select_region()
    monitor.poll_selection()
    assert monitor.target == (123,(200,100))
    assert monitor.region == (10,20,100,40)
    assert stopped == [True]
    assert not monitor.selection_timer.isActive()
    window.close()


def test_game_not_found_keeps_existing_region(app, paths, monkeypatch):
    import src.ui.chat_monitor_ui as ui
    monitor = ui.ChatMonitor(paths, lambda: None)
    monitor.region = (1,2,30,40)
    def missing(): raise ValueError('未找到游戏窗口')
    monkeypatch.setattr(ui, 'GameChatCapture', missing)
    monitor.select_region()
    assert '未找到游戏窗口' in monitor.status.text()
    assert monitor.region == (1,2,30,40)
    assert monitor.select_btn.isEnabled()
    monitor.shutdown()


def test_game_capture_timeout_cleans_up(app, paths, monkeypatch):
    import src.ui.chat_monitor_ui as ui
    monitor = ui.ChatMonitor(paths, lambda: None)
    stopped = []
    class Capture:
        def frame(self): return None
        def stop(self): stopped.append(True)
    monkeypatch.setattr(ui, 'GameChatCapture', Capture)
    monitor.select_region()
    monitor.selection_deadline = 0
    monitor.poll_selection()
    assert '超时' in monitor.status.text()
    assert stopped == [True]
    assert monitor.select_btn.isEnabled()
    assert not monitor.selection_timer.isActive()
    monitor.shutdown()
