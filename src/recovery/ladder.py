"""各模式、各线索允许的分级动作（06B §5）。

第 0 级（等待核实）不在这里：所有脱困都先松键等待数据可靠，由 supervisor 处理。
这里只负责“第 n 级用什么动作”；动作参数一律取**本拍新鲜**的定位，不用脱困开始时的旧坐标。
严格定点禁止原地跳（``hop``）以及任何为了让人物露出来的动作。
"""

from __future__ import annotations

from src.recovery.contract import RecoveryCommand

# 每个 (模式, 线索) 的动作级别；名字对应下面 _build 的分支
LADDERS = {
    ('stationary', 'off_route'): ('anchor', 'descend_anchor'),
    ('stationary', 'navigation_failed'): ('anchor', 'descend_anchor'),
    ('stationary', 'no_progress'): ('step_back', 'anchor', 'descend_anchor'),
    ('patrol', 'no_progress'): ('step_back', 'hop', 'route_or_goal'),
    ('patrol', 'navigation_failed'): ('target', 'route', 'descend_target'),
    ('patrol', 'off_route'): ('target', 'descend_target', 'route'),
}
ROPE = ('rope_exit', 'rope_side_jump', 'rope_slide')


def levels(mode: str, primary: str) -> tuple:
    if primary == 'unexpected_rope':
        return ROPE
    return LADDERS.get((mode, primary), ())


def _target(detail):
    target = (detail or {}).get('target') or detail
    pid, x = (target or {}).get('platform_id'), (target or {}).get('x')
    return (pid, float(x)) if isinstance(pid, int) and isinstance(x, (int, float)) else None


def build(mode: str, primary: str, level: int, inputs, detail: dict, params, nearest_route_point=None):
    """第 ``level`` 级（从 1 起）的动作；该级在当前现场不适用时返回 ``None``。"""
    names = levels(mode, primary)
    if not 1 <= level <= len(names):
        return None
    name = names[level-1]
    timeout = params.action_timeout_s
    pose = inputs.nav_pose
    anchor = inputs.anchor if mode == 'stationary' and inputs.anchor else None
    if name == 'anchor':
        if anchor is None:
            return None
        return RecoveryCommand('navigate', int(anchor[0]), float(anchor[1]), timeout_s=timeout, level=level,
                               note=f'第 {level} 级：导航回定点')
    if name == 'descend_anchor':
        if anchor is None:
            return None
        return RecoveryCommand('descend', int(anchor[0]), float(anchor[1]),
                               (('then', 'navigate'),), timeout_s=timeout, level=level,
                               note=f'第 {level} 级：从当前平台下跳，再导航回定点')
    if name == 'step_back':
        direction = 'left' if inputs.facing == 'right' else 'right' if inputs.facing == 'left' else None
        if direction is None:
            return None
        return RecoveryCommand('step_back', pose.get('platform'), pose.get('x'),
                               (('direction', direction), ('ms', params.step_back_ms)),
                               timeout_s=timeout, level=level, note=f'第 {level} 级：反向小步后交回原任务')
    if name == 'hop':
        return RecoveryCommand('hop', pose.get('platform'), pose.get('x'),
                               (('direction', inputs.facing), ('ms', params.hop_ms)),
                               timeout_s=timeout, level=level, note=f'第 {level} 级：原地跳一次越过小台阶')
    if name in ('target', 'descend_target', 'route_or_goal'):
        target = _target(detail)
        if target is None and name == 'route_or_goal' and inputs.goal:
            target = (int(inputs.goal[0]), float(inputs.goal[1]))
        if name == 'route_or_goal' and nearest_route_point is not None:
            target = nearest_route_point(pose) or target
        if target is None:
            return None
        if name == 'descend_target':
            return RecoveryCommand('descend', target[0], target[1], (('then', 'navigate'),),
                                   timeout_s=timeout, level=level, note=f'第 {level} 级：下跳后导航回目标')
        return RecoveryCommand('navigate', target[0], target[1], timeout_s=timeout, level=level,
                               note=f'第 {level} 级：重新规划去 P{target[0]}')
    if name == 'route':
        point = nearest_route_point(pose) if nearest_route_point is not None else None
        if point is None:
            return None
        return RecoveryCommand('navigate', int(point[0]), float(point[1]), timeout_s=timeout, level=level,
                               note=f'第 {level} 级：回到最近的路线点 P{point[0]}')
    if name in ROPE:
        notes = {'rope_exit': '沿绳爬向出口平台', 'rope_side_jump': '朝下方有平台的一侧跳离绳子',
                 'rope_slide': '按住下键滑到绳底'}
        return RecoveryCommand(name, pose.get('platform'), pose.get('x'), (('rope_id', pose.get('rope')),),
                               timeout_s=timeout, level=level, note=f'第 {level} 级：{notes[name]}')
    return None
