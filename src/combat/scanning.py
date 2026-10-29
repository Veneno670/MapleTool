"""宽平台在五秒清完等待内扫描；只调用 M3 行走，不改变静态巡逻顺序。"""
from src.combat.approach import rope_safe_positions
from src.combat.models import CombatAction
from src.combat.patrol.dynamic import PatrolState
from src.combat.targeting import can_attack, live_mobs, mob_platform


class PlatformScanner:
    def __init__(self, map_doc, graph, cfg):
        self.graph, self.cfg = graph, cfg
        self.period = 1/cfg['combat']['fps']
        footholds = {s.id: p.id for p in graph.platforms.values() for s in p.segments}
        positions = {}
        for life in map_doc.get('life', []):
            if life.get('type') != 'm':
                continue
            pid = footholds.get(life.get('fh'))
            if pid is None:
                p = graph.platform_below(life['x'], life.get('cy', life.get('y')),
                                         tolerance=cfg['combat']['platform_tolerance_px'])
                pid = p.id if p else None
            if pid is not None:
                positions.setdefault(pid, []).append(float(life['x']))
        self.endpoints = {}
        for pid, xs in positions.items():
            platform = graph.platforms[pid]
            lo, hi = platform.x_min+cfg['motion']['edge_margin'], platform.x_max-cfg['motion']['edge_margin']
            if lo <= hi and max(xs)-min(xs) >= cfg['patrol']['scan_min_span_px']:
                self.endpoints[pid] = tuple(rope_safe_positions(
                    [max(lo, min(hi, x)) for x in (min(xs), max(xs))], platform, graph, cfg))
        self._visit = None
        self._covered = set()
        self._destination = None

    def next_action(self, perception, patrol, now):
        pose = perception.get('pose', {})
        pid = pose.get('platform')
        if (patrol.state != PatrolState.COMBAT or patrol.current is None
                or pid != patrol.current.platform_id or not can_attack(perception)
                or pid not in self.endpoints or patrol.last_fresh is None):
            return None
        if any(mob_platform(m, self.graph, self.cfg['combat']['platform_tolerance_px']) == pid
               for m in live_mobs(perception)):
            return None
        # 预留一周期回收线程。完成/失败/发现怪物均不刷新 last_fresh。
        remaining = self.cfg['patrol']['idle_threshold_s']-(now-patrol.last_fresh)-self.period
        if remaining <= 1e-8:
            return None
        visit = (pid, patrol.last_transition)
        if visit != self._visit:
            self._visit, self._covered, self._destination = visit, set(), None
        x = pose['x']
        self._covered.update(e for e in self.endpoints[pid]
                             if abs(e-x) <= self.cfg['motion']['walk_tolerance'])
        if self._destination in self._covered:
            self._destination = None
        pending = [e for e in self.endpoints[pid] if e not in self._covered]
        if not pending:
            return None
        if self._destination is None:
            self._destination = min(pending, key=lambda e: (abs(e-x), e))
        step = self.cfg['patrol']['scan_step_px']
        target = x+max(-step, min(step, self._destination-x))
        candidates = rope_safe_positions([target], self.graph.platforms[pid], self.graph, self.cfg)
        target = min(candidates, key=lambda e: abs(e-target))
        if abs(target-x) <= self.cfg['motion']['walk_tolerance']:
            return None
        return CombatAction('walk', pid, target, timeout_s=remaining)
