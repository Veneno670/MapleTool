"""脱困动作执行器：运行在 ``CombatLoop`` 的动作线程内（06B §8）。

只调用现有 motion / navigator / driver 接口，不做成败判断以外的决策：
脱困是否成功最终由 supervisor 用动作之后的新鲜观测核验。``navigate`` / ``walk`` 不进这里，
仍走战斗循环现有的 ``CombatAction`` 路径。
"""

from __future__ import annotations

from typing import Callable

from src.input.humanize import hold_s
from src.recovery.contract import RecoveryCommand

DESCENT = ('down_jump', 'walk_off')


def _pose(core):
    # 最新有效定位；超时没有定位时 motion 会抛 MotionAborted，交给动作线程记为失败
    return core.motion._pose()


def run(core, command: RecoveryCommand, wait: Callable[[float], None]) -> dict:
    """执行一条脱困指令，返回 ``{'ok', 'reason', 'landed'}``；被取消时由 ``wait`` 抛出中断。"""
    handler = {'step_back': _step_back, 'hop': _hop, 'descend': _descend, 'rope_exit': _rope_exit,
               'rope_side_jump': _rope_side_jump, 'rope_slide': _rope_slide}.get(command.kind)
    if handler is None:
        return {'ok': False, 'reason': f'unsupported:{command.kind}', 'landed': None}
    try:
        return handler(core, command, wait)
    finally:
        getattr(core.driver, 'release_soft', core.driver.release_all)()


def _hold(core, key, seconds, wait):
    core.driver.key_down(key)
    try:
        wait(seconds)
    finally:
        core.driver.key_up(key)


def _step_back(core, command, wait):
    """反向小步：只在平台安全区内走，距边缘不足 edge_margin 就缩短或放弃。"""
    direction = command.param('direction')
    if direction not in ('left', 'right'):
        return {'ok': False, 'reason': 'no_direction', 'landed': None}
    motion = core.motion
    pose = _pose(core)
    platform = motion.graph.platforms.get(pose.platform_id)
    if platform is None:
        return {'ok': False, 'reason': 'no_platform', 'landed': None}
    seconds = hold_s(core.driver, 'recovery_step_back', float(command.param('ms', 400)) / 1000)
    margin = float(motion.p.edge_margin)
    room = (pose.x-platform.x_min if direction == 'left' else platform.x_max-pose.x)-margin
    speed = float(motion.walk_speed)
    if room <= 0:
        return {'ok': False, 'reason': 'no_room', 'landed': pose.platform_id}
    seconds = min(seconds, room/speed)
    _hold(core, direction, seconds, wait)
    settle_s = hold_s(core.driver, 'settle', motion.p.settle_ms / 1000) if motion.p.settle_ms > 0 else 0.0
    wait(settle_s)
    return {'ok': True, 'reason': '', 'landed': pose.platform_id}


def _hop(core, command, wait):
    direction = command.param('direction')
    seconds = hold_s(core.driver, 'recovery_hop', float(command.param('ms', 80)) / 1000)
    held = direction if direction in ('left', 'right') else None
    if held:
        core.driver.key_down(held)
    try:
        if held:
            lead = hold_s(core.driver, 'pre_run', 0.0)
            if lead > 0:
                wait(lead)
        _hold(core, 'jump', seconds, wait)
        landed = core.motion.wait_landing()
    finally:
        if held:
            core.driver.key_up(held)
    return {'ok': landed is not None, 'reason': '' if landed is not None else 'not_landed', 'landed': landed}


def _descend(core, command, wait):
    """从当前平台选一条能通往目标平台的下降边执行，再导航到目标（06B §5.2/§5.3）。"""
    from src.topology.planner import find_path
    motion = core.motion
    pose = _pose(core)
    cur = pose.platform_id
    goal = command.platform_id
    if cur is None or goal is None:
        return {'ok': False, 'reason': 'no_platform', 'landed': None}
    candidates = []
    for edge in motion.graph.edges:
        if edge.source != cur or edge.action not in DESCENT:
            continue
        mid = (edge.landing[0]+edge.landing[1])/2
        plan = find_path(motion.graph, edge.target, mid, goal, motion.walk_speed)
        if plan is None and edge.target != goal:
            continue
        cost = edge.cost+(plan.total_time if plan is not None else 0.)
        reach = abs(pose.x-(edge.takeoff[0]+edge.takeoff[1])/2)/motion.walk_speed
        candidates.append((cost+reach, edge))
    if not candidates:
        return {'ok': False, 'reason': 'no_descent_edge', 'landed': cur}
    edge = min(candidates, key=lambda c: c[0])[1]
    result = motion.execute(edge)
    if not result.ok and result.landed is None:
        return {'ok': False, 'reason': result.reason or 'descent_failed', 'landed': None}
    if command.param('then') == 'navigate':
        nav = core.navigator.navigate(goal, command.x)
        return {'ok': bool(nav.ok), 'reason': nav.reason, 'landed': nav.final_platform}
    return {'ok': bool(result.ok), 'reason': result.reason, 'landed': result.landed}


def _rope(core):
    pose = _pose(core)
    rope = next((r for r in core.motion.graph.ropes if r.id == pose.rope_id), None)
    return pose, rope


def _rope_exit(core, command, wait):
    """沿绳爬向有出口平台的一端：悬空锁链（uf=0 带 climb_jump）爬顶侧跳出绳，避免滑入岩浆；否则按常规向上或向下。"""
    motion = core.motion
    pose, rope = _rope(core)
    if rope is None:
        landed = pose.platform_id
        return {'ok': landed is not None, 'reason': '' if landed is not None else 'not_on_rope', 'landed': landed}
    if not rope.upper_exit and hasattr(motion, '_finish_climb_jump'):
        jump_edge = next((e for e in motion.graph.edges if e.action == 'climb_jump' and e.rope_id == rope.id), None)
        if jump_edge is not None:
            landed, reason = motion._finish_climb_jump(jump_edge, rope)
            return {'ok': landed is not None, 'reason': reason or ('' if landed is not None else 'not_landed'),
                    'landed': landed}
    above = motion.graph.platform_below(rope.x, rope.y1-1, tolerance=4.)
    key = 'up' if rope.upper_exit and above is not None else 'down'
    core.driver.key_down(key)
    try:
        landed = motion.wait_landing(timeout=min(command.timeout_s, motion.p.climb_timeout))
    finally:
        core.driver.key_up(key)
    return {'ok': landed is not None, 'reason': '' if landed is not None else 'not_landed', 'landed': landed}


def _rope_side_jump(core, command, wait):
    """朝下方附近有平台的一侧跳离绳子。"""
    motion = core.motion
    pose, rope = _rope(core)
    if rope is None:
        return {'ok': pose.platform_id is not None, 'reason': '', 'landed': pose.platform_id}
    best = None
    for side, dx in (('left', -40.), ('right', 40.)):
        below = motion.graph.platform_below(rope.x+dx, pose.feet_y)
        if below is not None:
            drop = below.surface_y_at(rope.x+dx) - pose.feet_y
            if best is None or drop < best[0]:
                best = (drop, side)
    if best is None:
        return {'ok': False, 'reason': 'no_side_platform', 'landed': None}
    side = best[1]
    core.driver.key_down(side)
    try:
        lead = hold_s(core.driver, 'teleport_lead', 0.0)
        if lead > 0:
            wait(lead)
        _hold(core, 'jump', hold_s(core.driver, 'rope_side_jump', .08), wait)
        landed = motion.wait_landing()
    finally:
        core.driver.key_up(side)
    return {'ok': landed is not None, 'reason': '' if landed is not None else 'not_landed', 'landed': landed}


def _rope_slide(core, command, wait):
    motion = core.motion
    core.driver.key_down('down')
    try:
        landed = motion.wait_landing(timeout=min(command.timeout_s, motion.p.climb_timeout))
    finally:
        core.driver.key_up('down')
    return {'ok': landed is not None, 'reason': '' if landed is not None else 'not_landed', 'landed': landed}
