"""M5地图风险聚类和路线提示；不修改M3拓扑，也不自行发键。"""
from src.common.skills import selected_skill
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from src.combat.sites import _safe_anchor
from src.combat.sweep.route import SweepPoint
from src.combat.targeting import coverage_at


class HazardStore:
    def __init__(self, map_id, path=None):
        self.map_id = str(map_id)
        directory = Path(path) if path is not None else Path(__file__).resolve().parents[3] / '.runtime/combat/map_hazards'
        name = ''.join(c for c in self.map_id if c.isalnum() or c in '-_') or 'unknown'
        self.path = directory / f'{name}.json'
        self.clusters = []
        try:
            payload = json.loads(self.path.read_text(encoding='utf-8'))
            if payload['map_id'] == self.map_id:
                clusters = payload['clusters']
                if not isinstance(clusters, list):
                    raise ValueError('风险簇格式无效')
                for c in clusters:
                    if (not isinstance(c['platform_id'], int) or not math.isfinite(c['x'])
                            or not isinstance(c['count'], int) or c['count'] < 1
                            or not isinstance(c['types'], dict)
                            or not math.isfinite(c['time'])):
                        raise ValueError('风险簇内容无效')
                self.clusters = clusters
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.clusters, sort_keys=True).encode()).hexdigest()

    def record(self, platform_id, x, kind, now):
        if not isinstance(platform_id, int) or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x, now)):
            return
        near = [c for c in self.clusters if c['platform_id'] == platform_id and abs(c['x'] - x) <= 40]
        if near:
            cluster = min(near, key=lambda c: abs(c['x'] - x))
            cluster['x'] = (cluster['x'] * cluster['count'] + x) / (cluster['count'] + 1)
            cluster['count'] += 1
            cluster['types'][kind] = cluster['types'].get(kind, 0) + 1
            cluster['time'] = now
        else:
            self.clusters.append(dict(platform_id=platform_id, x=float(x), types={kind: 1}, time=now, count=1))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             suffix='.tmp', delete=False) as stream:
                name = stream.name
                json.dump(dict(map_id=self.map_id, clusters=self.clusters), stream, ensure_ascii=False, indent=2)
            os.replace(name, self.path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    def ahead(self, platform_id, x, direction, distance=30.):
        """补跳簇位于行进方向前方30px时返回提示，停滞门控由loop负责。"""
        if direction not in (-1, 1):
            return None
        ahead = [c for c in self.clusters if c['platform_id'] == platform_id
                 and 'sweep_unstick_jump' in c['types'] and 0 <= (c['x'] - x) * direction <= distance]
        return min(ahead, key=lambda c: abs(c['x'] - x)) if ahead else None

    def recommendations(self, graph):
        return [dict(c, foothold_ids=[s.id for s in graph.platforms[c['platform_id']].segments
                                     if min(s.x1, s.x2) <= c['x'] <= max(s.x1, s.x2)],
                     suggestion='建议M3补地图拓扑：核查台阶/遮挡')
                for c in self.clusters if c['platform_id'] in graph.platforms]

    def adjust_plan(self, plan, spawns, graph, cfg):
        """避让后仍覆盖原路线点能打到的出生点；无可行位置时保留并标注。"""
        plan.hazards = self.recommendations(graph)[:10]
        plan.hazard_unavoidable, plan.jump_segments = [], []
        clear = cfg['sweep'].get('hazard_clear_px', 60.)
        skill = selected_skill(cfg)
        inset = cfg['combat']['attack_range_margin_px']

        def covered(point):
            platform = graph.platforms[point.platform_id]
            return {s.id for s in spawns if coverage_at(
                [{'world_bbox': (s.x - 31, s.cy - 51, 62, 51)}], point.x,
                platform.surface_y_at(point.x), skill, inset)}

        for label in ('main', 'tower'):
            points = getattr(plan, label)
            for i, point in enumerate(points):
                clusters = [c for c in self.clusters if c['platform_id'] == point.platform_id]
                nearby = [c for c in clusters if abs(c['x'] - point.x) < clear]
                if not nearby:
                    continue
                platform = graph.platforms[point.platform_id]
                wanted = covered(point)
                from src.combat.sweep.route import effective_coverage, point_units
                before = effective_coverage(spawns, point_units(points), graph, cfg,
                                             bidirectional=label == 'main')
                candidates = [c['x'] + sign * clear for c in nearby for sign in (-1, 1)]
                safe = []
                for x in candidates:
                    x = _safe_anchor(x, platform, graph, cfg)
                    if x is None or any(abs(x - c['x']) < clear for c in clusters):
                        continue
                    candidate = SweepPoint(point.platform_id, x)
                    moved = points[:i]+[candidate]+points[i+1:]
                    after = effective_coverage(spawns, point_units(moved), graph, cfg,
                                              bidirectional=label == 'main')
                    if wanted <= covered(candidate) and all(after[s]+1e-9 >= value for s, value in before.items()):
                        safe.append(candidate)
                if safe:
                    points[i] = min(safe, key=lambda p: (abs(p.x - point.x), p.x))
                else:
                    plan.hazard_unavoidable.append(dict(phase=label, platform_id=point.platform_id, x=point.x))
            for a, b in zip(points, points[1:] + points[:1]):
                if a.platform_id != b.platform_id or a.x == b.x:
                    continue
                for c in self.clusters:
                    if (c['platform_id'] == a.platform_id and 'sweep_unstick_jump' in c['types']
                            and min(a.x, b.x) <= c['x'] <= max(a.x, b.x)):
                        plan.jump_segments.append(dict(phase=label, platform_id=a.platform_id,
                                                       x=c['x'], direction=1 if b.x > a.x else -1))
        return plan
