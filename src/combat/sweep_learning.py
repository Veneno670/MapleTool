"""扫荡导航结果学习及圈边界校准策略；不依赖动作线程或会话锁。"""
import math

from src.topology.planner import landing_x


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def record_sweep_result(costs, result, *, kind, start_x=None, start_pid=None, goal_x=None):
    """只学习已执行的M3步骤；未知起跳位置按零步行估计。返回有效样本数。"""
    if costs is None:
        return 0
    if kind == 'walk':
        # 施法中断的步行没有走完全程，不能用目标距离学习。
        if result.get('reason') in ('priority_attack', 'sweep_attack', 'sweep_stop_cast', 'cancelled', '急停'):
            return 0
        timing = result.get('timing') or {}
        start, end = timing.get('walk_start'), timing.get('walk_end')
        if not all(_finite(v) for v in (start_x, goal_x, start, end)) or end < start:
            return 0
        predicted = costs.predict_hop(None, abs(goal_x-start_x))
        if predicted <= 0:
            return 0
        costs.record_hop(None, None, predicted, end-start, result.get('ok') is True)
        return 1
    if kind != 'navigate':
        return 0
    count, x, pid = 0, start_x, start_pid
    steps = result.get('motion_steps') or []
    if not isinstance(steps, (list, tuple)):
        return 0
    for step in steps:
        if not isinstance(step, dict):
            x, pid = None, None
            continue
        edge_id, action, actual = step.get('edge'), step.get('action'), step.get('elapsed')
        edge = costs.edges.get(edge_id) if isinstance(edge_id, int) else None
        if (edge is None or action != edge.action or not _finite(actual) or actual < 0
                or type(step.get('ok')) is not bool):
            x, pid = None, None
            continue
        takeoff = min(max(x, edge.takeoff[0]), edge.takeoff[1]) if _finite(x) and pid == edge.source else None
        walk_px = abs(takeoff-x) if takeoff is not None else 0.
        predicted = costs.predict_hop(action, walk_px, edge_id)
        costs.record_hop(action, edge_id, predicted, actual, step['ok'])
        count += int(predicted > 0)
        # 失败重试或未知起点不推测落点，避免把错误距离归入后一条边。
        x = landing_x(edge, takeoff) if step['ok'] and takeoff is not None else None
        pid = edge.target if step['ok'] else None
    return count


class SweepLearning:
    def __init__(self, costs, cfg):
        self.costs = costs
        settings = cfg.get('sweep', {})
        self.cold_start = not costs.cache_loaded
        self.calibration_laps = max(0, int(settings.get('calibration_laps', 1)))
        self.threshold = float(settings.get('rebuild_threshold', .15))
        self.min_samples = max(1, int(cfg.get('costs', {}).get('rebuild_min_samples', 3)))
        self.min_loop_s = float(settings.get('min_loop_s', 5.))

    def calibrating(self, laps):
        return self.cold_start and laps < self.calibration_laps

    def ring_seconds(self, points):
        if not points:
            return 0.
        total = 0.
        for a, b in zip(points, points[1:]+points[:1]):
            value = self.costs.predict_leg(a.platform_id, a.x, b.platform_id, b.x)
            if value is None or not math.isfinite(value):
                return math.inf
            total += value
        return max(self.min_loop_s, total)

    def should_rebuild(self, points, baseline_s, *, at_boundary):
        """是否请求后台重建；实际替换仍由会话在随后圈边界执行。"""
        if (not at_boundary or self.threshold <= 0 or not _finite(baseline_s) or baseline_s <= 0
                or not any(s['count'] >= self.min_samples for s in self.costs.corrections.values())):
            return False
        predicted = self.ring_seconds(points)
        return math.isfinite(predicted) and abs(predicted-baseline_s)/baseline_s > self.threshold
