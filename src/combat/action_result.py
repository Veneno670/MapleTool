"""移动结果的取消分类，供失败计数和成本学习共同使用。"""


_CANCEL_REASONS = frozenset((
    'focus_lost', 'input_blocked', 'user_stop', 'user_pause', 'cancelled', '急停',
    '游戏窗口不在前台或输入已被禁用',
    'priority_attack', 'sweep_attack', 'sweep_stop_cast', 'patrol_off_route',
    'lie_detector_pause', 'anchor_sweep', 'recovery_takeover', 'chase_engage', 'single_switch',
))


def action_cancelled(result):
    # 新动作携带结构化标记；原因兼容导航层及历史结果。
    if result.get('reason') == 'action_timeout':
        return False
    return bool(result.get('cancelled')) or result.get('reason') in _CANCEL_REASONS
