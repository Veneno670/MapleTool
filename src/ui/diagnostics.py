"""人物识别状态的显示文字（总览状态栏用）。"""


# 人物识别原因（SelfObservation.reason）的中文说明；未列出的显示英文原样，便于排查
SELF_REASONS = {
    'templates_missing': '缺少角色模板', 'paused': '会话暂停中', 'no_strong_evidence': '未看到完整名字',
    'acquiring': '正在确认身份', 'acquire_multiple_strong': '画面里有多个相同名字',
    'acquire_in_other_region': '名字落在其他玩家位置', 'tracked_strong': '看到完整名字',
    'tracked_weak': '只看到部分特征', 'occluded_estimated': '被遮挡，按小地图与镜头估计',
    'occluded_unusable': '被遮挡，位置依据不足', 'ambiguous_overlap': '与其他玩家重叠，暂时分不清',
    'ambiguous_clusters': '附近有两个相似人物，暂时分不清', 'identity_switched': '身份已切换',
    'lost_timeout': '太久没看到自己，已丢失', 'dot_untrusted': '小地图黄点不可信',
    'scene_unmeasured': '无法测量镜头移动', 'error_over_limit': '估计误差过大',
    'world_jump': '定位跳变', 'out_of_frame': '估计位置在画面外', 'estimate_expired': '遮挡估计超时',
    'visual_conflict': '画面与估计矛盾', 'pose_unavailable': '小地图定位不可用',
    'map_changed': '地图已切换', 'session_changed': '新会话', 'shape_changed': '窗口尺寸变化',
}


def self_reason_text(reason) -> str:
    reason = str(reason or '')
    if reason.startswith('challenger_rejected_'):
        return '已拒绝疑似冒认'
    return SELF_REASONS.get(reason, reason or '原因未知')


# 总览状态栏：短文字 + 色调（ok / warn / idle），完整原因放在悬停提示里
SELF_STATUS_TEXTS = ('人物：—', '人物：直接看见', '人物：看见（弱）', '人物：估计 ±00px', '人物：未识别',
                     '人物：确认中', '人物：已丢失', '人物：缺少模板', '人物：已暂停', '人物：位置不可用')


def self_status(state, stale=False, *, missing_s=0.0, character_name=''):
    """返回 (状态栏文字, 色调, 悬停提示)。"""
    if stale or not isinstance(state, dict):
        return '人物：—', 'idle', '人物识别：暂无新鲜数据'
    identity, position = state.get('identity'), state.get('position')
    reason = self_reason_text(state.get('reason'))
    ambiguous = '；身份暂时分不清，不会换人' if identity == 'ambiguous' else ''
    if position == 'visual':
        strong = state.get('evidence') == 'strong'
        return ('人物：直接看见' if strong else '人物：看见（弱）', 'ok' if strong else 'warn',
                f'人物识别：直接看见自己（{"完整名字" if strong else "部分特征"}）{ambiguous}')
    if position == 'estimated':
        error = state.get('error_screen') or (0., 0.)
        px = max(float(error[0]), float(error[1]))
        return (f'人物：估计 ±{px:.0f}px', 'warn',
                f'人物识别：{reason}，误差 ±{px:.0f}px{ambiguous}')
    raw_reason = state.get('reason')
    if raw_reason == 'templates_missing':
        return '人物：缺少模板', 'warn', f'人物识别：{reason}（请先截取角色模板）'
    if raw_reason == 'paused':
        return '人物：已暂停', 'idle', f'人物识别：{reason}'
    try:
        missing_val = float(missing_s or 0.0)
    except (TypeError, ValueError):
        missing_val = 0.0
    if missing_val >= 6.0:
        target = f'「{character_name}」' if character_name else '当前角色'
        return (f'人物：未找到{target}', 'warn',
                f'人物识别：已连续 {missing_val:.0f} 秒未找到{target}（{reason}；请检查是否选错角色或名牌被遮挡）')
    text = {'unknown': '人物：未识别', 'acquiring': '人物：确认中', 'lost': '人物：已丢失'}.get(identity)
    if text is None:
        text = '人物：位置不可用'
    return text, 'idle', f'人物识别：{reason}（攻击暂停，不会为此移动）'
