from src.ui.event_mapping import focus_pause_notice


def test_focus_notice_counts_down_dual_pc_window_recovery():
    state = {'focus_remaining_s': 29.2}
    assert '剩余 30 秒' in focus_pause_notice(state)
    state['focus_remaining_s'] = 18.1
    assert '剩余 19 秒' in focus_pause_notice(state)
    assert '画面恢复即继续' in focus_pause_notice(state)
    state['focus_remaining_s'] = -1
    assert '剩余 0 秒' in focus_pause_notice(state)
    assert '等待画面恢复' in focus_pause_notice({})
