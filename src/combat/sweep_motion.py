"""扫荡明确下降边的连续走出；复用M3定位、空中松键及落地确认。"""
import math

from src.input.input_driver import InputBlocked
from src.motion.controller import EdgeResult, MotionAborted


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


def execute_descent(motion, edge):
    """到源平台边缘前不松键停稳；墙、取消、失焦及定位丢失仍有界退出。"""
    motion.samples = []
    start = motion.clock()
    landed, reason = None, ''
    try:
        if not is_continuous_descent(motion.graph, edge):
            raise MotionAborted('不是可连续走出的下降边')
        if motion.cancel.is_set():
            raise MotionAborted('急停')
        pose = motion._pose()
        if pose.platform_id != edge.source or pose.rope_id is not None:
            raise MotionAborted('下降起点平台已改变')
        source = motion.graph.platforms[edge.source]
        exit_x = source.x_max if edge.direction == 'right' else source.x_min
        # 沿用M3步行距离预算，直接走出时同时覆盖接近端点和出边两段。
        limit = abs(exit_x-pose.x)/motion.walk_speed*1.6+2.
        motion.driver.key_down(edge.direction)
        while True:
            pose = motion._pose()
            if pose.platform_id != edge.source:
                sign = 1 if edge.direction == 'right' else -1
                surface_y = source.surface_y_at(min(max(pose.x, source.x_min), source.x_max))
                # 源平台上的台阶补跳/击退可短暂腾空，不能当成已经走出端点。
                if (pose.platform_id is not None or sign*(pose.x-exit_x) >= 0 or surface_y is None
                        or pose.feet_y >= surface_y):
                    break
            if motion.clock()-start > limit:
                raise MotionAborted('走不出平台（可能有墙）')
            motion._tick()
        motion._hold_until_over(edge.direction, edge, timeout=edge.cost+2., after=0.)
        landed = motion.wait_landing(timeout=1.5, exclude=edge.source)
        if landed != edge.target:
            reason = f'落在 P{landed}，目标 P{edge.target}'
    except (MotionAborted, InputBlocked) as exc:
        reason = str(exc)
    finally:
        motion.driver.release_all()
    return EdgeResult(landed == edge.target, edge.id, edge.action, landed, reason,
                      round(motion.clock()-start, 3), motion.samples)
