"""范围优先、最近且可达；死亡动画额外过滤，处理 F55。"""
from dataclasses import dataclass
import math

from src.topology.planner import find_path


def finite_position(value):
    try:
        return len(value) == 2 and all(math.isfinite(float(v)) for v in value)
    except (TypeError, ValueError, OverflowError):
        return False


def live_mobs(perception):
    if not perception or perception.get('stale', True) or perception.get('error'):
        return []
    pose = perception.get('pose', {})
    if not pose.get('ok') or not finite_position((pose.get('x'), pose.get('feet_y'))):
        return []
    return [m for m in perception.get('mobs', [])
            if m.get('fresh') is True and not str(m.get('action', '')).startswith('die')
            and finite_position(m.get('world')) and isinstance(m.get('track_id'), int)]


def can_attack(perception):
    # 技能框相交不代表可以施法：挂绳或尚未落台时，游戏会忽略攻击键。
    pose = (perception or {}).get('pose', {})
    return (pose.get('ok') and pose.get('grounded') is not False
            and isinstance(pose.get('platform'), int)
            and pose.get('rope') is None
            and finite_position((pose.get('x'), pose.get('feet_y'))))


def mob_platform(mob, graph, tolerance):
    # M4 没有 platform_id；投影锚点是怪物脚底，交给既有拓扑表面查询。
    if mob.get('platform_id') in graph.platforms:
        return mob['platform_id']
    if not finite_position(mob.get('world')):
        return None
    p = graph.platform_below(*mob['world'], tolerance=tolerance)
    return p.id if p else None


def candidate_positions(target_x, platform, cfg):
    offset, margin = cfg['combat']['approach_offset_px'], cfg['motion']['edge_margin']
    lo, hi = platform.x_min+margin, platform.x_max-margin
    return [max(lo, min(hi, target_x+d)) if lo <= hi else (lo+hi)/2 for d in (-offset, 0, offset)]


def coverage_at(mobs, x, y, skill, inset):
    if y is None:
        return 0
    lt, rb = skill['range']['lt'], skill['range']['rb']
    ox, oy = skill['origin_offset']
    count = 0
    for m in mobs:
        box = m.get('world_bbox')
        if not box or len(box) != 4 or not finite_position(box[:2]) or not finite_position(box[2:]):
            continue
        bx, by, bw, bh = box
        if (bw > 0 and bh > 0 and bx < x+ox+rb[0]-inset and bx+bw > x+ox+lt[0]+inset
                and by < y+oy+rb[1]-inset and by+bh > y+oy+lt[1]+inset):
            count += 1
    return min(count, 6, int(skill['mob_count']))


@dataclass(frozen=True)
class CombatTarget:
    track_id: int
    mob_id: str
    world_pos: tuple[float, float]
    in_range: bool
    distance: float
    platform_id: int | None
    path_length: int


class TargetSelector:
    def __init__(self, graph, cfg):
        self.graph, self.cfg = graph, cfg
        self.last_attacked = {}
        self.failures = {}
        self.unreachable_until = {}

    def mark_attacked(self, ids, now):
        self.last_attacked.update({i: now for i in ids})

    def mark_failed(self, track_id, now):
        count = self.failures.get(track_id, 0) + 1
        self.failures[track_id] = count
        if count >= self.cfg['combat']['max_retries']:
            self.unreachable_until[track_id] = now + self.cfg['combat']['unreachable_s']

    def targets(self, perception, now):
        combat = self.cfg['combat']
        self.last_attacked = {i: t for i, t in self.last_attacked.items()
                              if now-t < combat['recent_attack_s']}
        for i, until in list(self.unreachable_until.items()):
            if now >= until:
                del self.unreachable_until[i]
                self.failures.pop(i, None)
        pose = perception.get('pose', {}) if perception else {}
        result = []
        if not can_attack(perception):
            return result
        mobs = live_mobs(perception)
        for m in mobs:
            tid = m['track_id']
            if tid in self.last_attacked or tid in self.unreachable_until:
                continue
            pid = mob_platform(m, self.graph, combat['platform_tolerance_px'])
            inside, hops = bool(m.get('in_range')), 0
            if not inside:
                start = pose.get('platform')
                if start not in self.graph.platforms or pid is None:
                    continue
                path = find_path(self.graph, start, pose['x'], pid, self.cfg['physics']['walk_speed'])
                if path is None:
                    continue
                hops = len(path.steps)
            result.append(CombatTarget(tid, str(m.get('mob_id', '')), tuple(m['world']), inside,
                                       math.dist((pose['x'], pose['feet_y']), m['world']), pid, hops))
        def rank(target):
            density = 0
            if not target.in_range:
                platform = self.graph.platforms[target.platform_id]
                density = max(coverage_at(mobs, x, platform.surface_y_at(x),
                                           self.cfg['skills']['thunderbolt'], combat['attack_range_margin_px'])
                              for x in candidate_positions(target.world_pos[0], platform, self.cfg))
            return (not target.in_range, -density, target.distance, target.path_length, target.track_id)
        return sorted(result, key=rank)

    def select(self, perception, now):
        targets = self.targets(perception, now)
        return targets[0] if targets else None
