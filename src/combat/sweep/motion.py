"""扫荡明确下降边的连续走出；复用M3定位、空中松键及落地确认。"""
import math

from src.input.input_driver import InputBlocked
from src.motion.base import EdgeResult, MotionAborted


def is_continuous_descent(graph, edge):
    """按实际出边/落点表面高度判定，不能用最终目标或平台平均高度代替。"""
    if edge.action != 'walk_off' or edge.direction not in ('left', 'right'):
        return False
    source, target = graph.platforms.get(edge.source), graph.platforms.get(edge.target)
    if source is None or target is None or edge.source == edge.target:
        return False
    exit_x = source.x_max if edge.direction == 'right' else source.x_min
    source_y = source.surface_y_at(exit_x)
    target_y = target.surface_y_at(sum(edge.landing)/2)
    return (source_y is not None and target_y is not None
            and math.isfinite(source_y) and math.isfinite(target_y) and target_y > source_y)


def is_seamless_joint(graph, edge, match_px):
    """同一地面被拆成两个平台：走出端点即踏上相邻平台，高差与水平间隙都在容差内。"""
    if (match_px <= 0 or edge.action != 'walk_off' or edge.direction not in ('left', 'right')
            or edge.source == edge.target):
        return False
    source, target = graph.platforms.get(edge.source), graph.platforms.get(edge.target)
    if source is None or target is None:
        return False
    exit_x = source.x_max if edge.direction == 'right' else source.x_min
    land = sum(edge.landing)/2
    source_y, target_y = source.surface_y_at(exit_x), target.surface_y_at(land)
    return (source_y is not None and target_y is not None and math.isfinite(source_y)
            and math.isfinite(target_y) and abs(target_y-source_y) <= match_px
            and abs(land-exit_x) <= match_px)


def is_continuous_edge(graph, edge, joint_px=0.):
    return is_continuous_descent(graph, edge) or is_seamless_joint(graph, edge, joint_px)


def same_surface(graph, pid, point_pid, x, match_px):
    """当前平台在x处与目标平台表面重合（重叠foothold），可直接在当前平台上走到该点。"""
    if pid == point_pid:
        return True
    here, there = graph.platforms.get(pid), graph.platforms.get(point_pid)
    if here is None or there is None or match_px <= 0 or not here.x_min <= x <= here.x_max:
        return False
    a, b = here.surface_y_at(x), there.surface_y_at(x)
    return a is not None and b is not None and abs(a-b) <= match_px


class CoastModel:
    """满速松键后的滑行距离；停稳复核时在线修正，范围受限。"""

    def __init__(self, coast_px, alpha=.3, low=0., high=80.):
        self.value, self.alpha, self.low, self.high = float(coast_px), alpha, low, high
        self.samples = 0

    def update(self, measured):
        if math.isfinite(measured):
            measured = min(max(measured, self.low), self.high)
            self.value += self.alpha*(measured-self.value)
            self.samples += 1


def flow_walk(motion, target, bounds=None, timeout=None, coast=None, settle=False, match_px=0.,
              teleport_not_before=0.):
    """扫荡行走：满速按住到预计滑行可达目标处松键；不刹车点按、不回头，余差由路线到点余量吸收。
    settle=True 时松键后等停稳（随后的M3动作本来也要停稳），并用实测滑行修正模型。"""
    p = motion.p
    coast = coast or CoastModel(30.)
    if bounds is not None:
        lo, hi = bounds[0]+p.edge_margin, bounds[1]-p.edge_margin
        target = min(max(target, lo), hi) if lo <= hi else (bounds[0]+bounds[1])/2
    pose = motion._pose()
    source = motion.graph.platforms.get(pose.platform_id)
    if source is None or pose.rope_id is not None:
        return False
    if abs(target-pose.x) <= p.walk_tolerance:
        return True
    sign = 1 if target > pose.x else -1
    key, other = ('right', 'left') if sign > 0 else ('left', 'right')
    limit = timeout or abs(target-pose.x)/motion.walk_speed*1.6+2.
    # 静止起步约100ms才动（F23）：至少按住该时长，避免短距离一下都不走。
    min_hold = max(p.pulse_on_ms/1000, .1)
    start = held_since = motion.clock()
    x0 = pose.x
    released = airborne = None
    allowed = getattr(motion, 'teleport_allowed', None)
    held = 0.

    def arrived_by_teleport():
        """瞬移落点已在滑行距离内：不再按方向键。11-14 实测瞬移后马上按下又松开（0~20ms，10 分钟 39 次），
        要靠最短按住补足兜底——这种点按正是 ESP32 卡键的诱因，直接不按。"""
        p2 = motion._pose()
        return sign*(target-p2.x) <= coast.value, p2.x

    def press_dir():
        """按方向键前先检查取消，并在后摇等待期间把取消事件传给驱动，消除瞬移/后摇后的 0ms 幻影点按（12-04）。"""
        if motion.cancel.is_set():
            raise MotionAborted('急停')
        try:
            motion.driver.key_down(key, cancel=motion.cancel)
        except TypeError:
            motion.driver.key_down(key)
        if motion.cancel.is_set():
            raise MotionAborted('急停')

    try:
        sampler = getattr(motion, 'sample_walk_tail_px', None)
        if sampler is not None:
            motion._current_tail_px = sampler()
        motion._release(other)
        if allowed is not None and allowed(pose, target):
            # 先瞬移再按方向键：刚放完技能还在后摇时，瞬移直接取消后摇（按方向键要等后摇做完）
            motion.teleport_toward(pose, target, not_before=teleport_not_before)
            if motion.cancel.is_set():
                raise MotionAborted('急停')
            done, released = arrived_by_teleport()
            if done:
                return _settled(motion, settle)
        press_dir()
        held_since = motion.clock()
        while motion.clock()-start < limit:
            pose = motion._pose()
            if pose.platform_id is None and pose.rope_id is None and source.x_min <= pose.x <= source.x_max:
                # 台阶补跳/击退的短暂腾空仍在源平台上方，不当作走出平台。
                airborne = motion.clock() if airborne is None else airborne
                if motion.clock()-airborne > 1.:
                    return False
                motion._tick()
                continue
            airborne = None
            if pose.rope_id is not None or pose.platform_id is None or (
                    pose.platform_id != source.id
                    and not same_surface(motion.graph, source.id, pose.platform_id, pose.x, match_px)):
                return False
            if allowed is not None and allowed(pose, target):
                # 瞬移后松了方向键：还没到就重新按下接着走，帧龄补偿从这里重新算
                motion.teleport_toward(pose, target, not_before=teleport_not_before)
                if motion.cancel.is_set():
                    raise MotionAborted('急停')
                done, released = arrived_by_teleport()
                if done:
                    return _settled(motion, settle)
                press_dir()
                held_since = motion.clock()
                continue
            # 定位帧滞后：只补偿本段持续按键期间的帧龄。
            age = max(0., min(motion.clock()-pose.t, motion.clock()-held_since))
            current = pose.x+sign*motion.walk_speed*age
            # 短距离须先看到定位确实起步再松键：按键短于起步延迟时一步都不走（实测P18上反复4次原地）。
            moved = sign*(pose.x-x0) >= min(STALL_PX, abs(target-x0)/2)
            if (motion.clock()-start >= min_hold and moved
                    and sign*(target-current) <= coast.value):
                released, held = current, motion.clock()-start
                break
            motion._tick()
        else:
            return False
    finally:
        motion._current_tail_px = None
        motion._release(key)
    if settle:
        stopped = motion._wait_still()
        # 只用满速后松键的样本校准；短促起步的滑行明显更短。
        if held >= .4:
            coast.update(sign*(stopped-released))
    return True


def _settled(motion, settle):
    """瞬移后不再走：需要停稳时等滑行结束（瞬移本身松键后也会滑一小段）。"""
    if settle:
        motion._wait_still()
    return True


STALL_S = 2.5     # 按住方向但x无进展的时长：长于施法动画停顿(≈0.9秒)与台阶补跳(1.5秒)才判为受阻
STALL_PX = 4.


class _Progress:
    """朝目标方向的净进展看门狗；施法停顿不累计，只有持续不动才判受阻。"""

    def __init__(self, motion, sign, x):
        self.motion, self.sign, self.best, self.at = motion, sign, x, motion.clock()

    def stalled(self, x):
        if self.sign*(x-self.best) >= STALL_PX:
            self.best, self.at = x, self.motion.clock()
        return self.motion.clock()-self.at > STALL_S


def _leave_source(motion, edge, joint, match_px=0.):
    """按住方向直到离开源平台；返回离开时的定位。重叠地面上定位在两平台间跳变不算离开。"""
    source = motion.graph.platforms[edge.source]
    exit_x = source.x_max if edge.direction == 'right' else source.x_min
    sign = 1 if edge.direction == 'right' else -1
    pose = motion._pose()
    progress = _Progress(motion, sign, pose.x)
    gap_since = None
    while True:
        pose = motion._pose()
        if joint and pose.platform_id is None and pose.rope_id is None:
            # 接缝处定位可能有一两帧不在任何平台；短时继续按住等踏上相邻平台，超时按普通走出处理。
            gap_since = motion.clock() if gap_since is None else gap_since
            if motion.clock()-gap_since <= .3:
                motion._tick()
                continue
        elif pose.platform_id is not None:
            gap_since = None
        on_source = pose.platform_id == edge.source or (
            pose.platform_id is not None and sign*(pose.x-exit_x) < 0
            and same_surface(motion.graph, edge.source, pose.platform_id, pose.x, match_px))
        if not on_source:
            surface_y = source.surface_y_at(min(max(pose.x, source.x_min), source.x_max))
            # 源平台上的台阶补跳/击退可短暂腾空，不能当成已经走出端点。
            if (pose.platform_id is not None or sign*(pose.x-exit_x) >= 0 or surface_y is None
                    or pose.feet_y >= surface_y):
                return pose
        if progress.stalled(pose.x):
            raise MotionAborted('走不出平台（可能有墙）')
        motion._tick()


def _hold_onto(motion, edge, timeout):
    """不松方向键下落/走上目标平台；读到其它平台返回该平台。"""
    start = motion.clock()
    while motion.clock()-start < timeout:
        pose = motion._pose()
        if pose.platform_id not in (None, edge.source):
            return pose.platform_id
        motion._tick()
    return None


def _continue_to(motion, edge, then_x, coast, match_px=0.):
    """落到末台后保持方向键继续走到then_x，按滑行提前松键。"""
    p, target = motion.p, motion.graph.platforms[edge.target]
    sign = 1 if edge.direction == 'right' else -1
    then_x = min(max(then_x, target.x_min+p.edge_margin), target.x_max-p.edge_margin)
    start = motion.clock()
    progress = _Progress(motion, sign, motion._pose().x)
    while True:
        pose = motion._pose()
        if pose.rope_id is not None or (pose.platform_id != edge.target and not same_surface(
                motion.graph, edge.target, pose.platform_id, pose.x, match_px)):
            return pose.platform_id
        age = max(0., min(motion.clock()-pose.t, motion.clock()-start))
        if sign*(then_x-(pose.x+sign*motion.walk_speed*age)) <= coast.value:
            return edge.target
        if progress.stalled(pose.x):
            raise MotionAborted('走不到末台路线点（可能有墙）')
        motion._tick()


def execute_descent_chain(motion, edges, joint_px=0., then_x=None, coast=None):
    """同方向连续下台阶：全程按住方向键，中间台阶不空中松键、不等落地确认；
    末台按原规则空中松键+落地确认，或继续同向走到then_x。返回(总结果, 逐边结果)。"""
    motion.samples = []
    start = motion.clock()
    steps, landed, reason = [], None, ''
    edge = edges[0] if edges else None
    try:
        if not edges:
            raise MotionAborted('下降链为空')
        direction = edges[0].direction
        for a, b in zip(edges, edges[1:]):
            if a.target != b.source or b.direction != direction:
                raise MotionAborted('下降链不连续')
        joints = [is_seamless_joint(motion.graph, e, joint_px) for e in edges]
        if any(not j and not is_continuous_descent(motion.graph, e) for e, j in zip(edges, joints)):
            raise MotionAborted('不是可连续走出的下降边')
        if motion.cancel.is_set():
            raise MotionAborted('急停')
        pose = motion._pose()
        if pose.rope_id is not None or not same_surface(
                motion.graph, edges[0].source, pose.platform_id, pose.x, joint_px):
            raise MotionAborted('下降起点平台已改变')
        motion.driver.key_down(direction)
        for i, (edge, joint) in enumerate(zip(edges, joints)):
            leg = motion.clock()
            last = i == len(edges)-1
            pose = _leave_source(motion, edge, joint, joint_px)
            if joint and same_surface(motion.graph, edge.target, pose.platform_id, pose.x, joint_px):
                landed = edge.target
            elif not last or then_x is not None:
                landed = _hold_onto(motion, edge, edge.cost+1.5)
            else:
                motion._hold_until_over(direction, edge, timeout=edge.cost+2., after=0.)
                landed = motion.wait_landing(timeout=1.5, exclude=edge.source)
            ok = landed == edge.target
            if ok and last and then_x is not None:
                landed = _continue_to(motion, edge, then_x, coast or CoastModel(30.), joint_px)
                ok = landed == edge.target
            steps.append(dict(edge=edge.id, action=edge.action, dir=edge.direction,
                              **{'from': edge.source, 'to': edge.target}, ok=ok, landed=landed,
                              reason='' if ok else f'落在 P{landed}，目标 P{edge.target}',
                              elapsed=round(motion.clock()-leg, 3)))
            if not ok:
                reason = steps[-1]['reason']
                motion._release(direction)
                if landed is None:
                    landed = motion.wait_landing(timeout=1.5, exclude=edge.source)
                break
    except (MotionAborted, InputBlocked) as exc:
        reason = str(exc)
        if edge is not None:
            steps.append(dict(edge=edge.id, action=edge.action, dir=edge.direction,
                              **{'from': edge.source, 'to': edge.target}, ok=False, landed=landed,
                              reason=reason, elapsed=round(motion.clock()-start, 3)))
    finally:
        external = getattr(motion.cancel, 'external', None)
        emergency = bool(external.is_set()) if external is not None else False
        if emergency:
            motion.driver.release_all()
        else:
            getattr(motion.driver, 'release_soft', motion.driver.release_all)()
    final = edges[-1] if edges else None
    ok = bool(edges) and not reason and landed == final.target
    result = EdgeResult(ok, final.id if final else -1, final.action if final else '', landed, reason,
                        round(motion.clock()-start, 3), motion.samples)
    return result, steps


def execute_descent(motion, edge, joint_px=0.):
    """到源平台边缘前不松键停稳；墙、取消、失焦及定位丢失仍有界退出。
    同高无缝衔接边（joint_px>0）踏上相邻平台即完成，不做空中松键和落地等待。"""
    result, _ = execute_descent_chain(motion, [edge], joint_px)
    if result.reason == '下降链为空':
        result.reason = '不是可连续走出的下降边'
    return result
