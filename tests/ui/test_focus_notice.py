from src.ui.event_mapping import focus_pause_notice


def test_focus_notice_counts_down_and_distinguishes_auto_return():
    state = {'focus_remaining_s': 29.2, 'focus_auto_return': True}
    assert '30 秒后自动切回' in focus_pause_notice(state)
    state['focus_remaining_s'] = 18.1
    assert '19 秒后自动切回' in focus_pause_notice(state)
    state['focus_auto_return'] = False
    assert '剩余 19 秒' in focus_pause_notice(state)
    assert '超时停止' in focus_pause_notice(state)
    state['focus_remaining_s'] = -1
    assert '剩余 0 秒' in focus_pause_notice(state)
