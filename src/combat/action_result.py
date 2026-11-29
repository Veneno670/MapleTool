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


OUTCOMES = ('done', 'interrupted', 'failed')


def action_outcome(result):
    """动作结果归三类（11-28）：done 完成；interrupted 主动中断（追到怪停步出手、改换目标、暂停等，
    ok 仍为 False，巡逻逻辑照旧按它处理）；failed 真失败（一步没走、超时、走不到）。只用于记录与统计。"""
    if result.get('ok'):
        return 'done'
    return 'interrupted' if action_cancelled(result) else 'failed'
