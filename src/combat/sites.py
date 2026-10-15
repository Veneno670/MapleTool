"""双清工作点与拴绳过滤；几何可打集合不代表真实命中或确认清空。"""
from src.common.skills import selected_skill
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path

from src.combat.approach import rope_safe_positions
from src.combat.targeting import coverage_at, finite_position, mob_platform


@dataclass(frozen=True)
class SpawnPoint:
    id: int
    platform_id: int
    x: float
    cy: float
    zone: tuple[float, float]
    mob_id: str | None = None


@dataclass(frozen=True)
class WorkSite:
    id: int
    platform_id: int
    anchor_x: float
    window: tuple[float, float]
    hittable: frozenset[int]
    hittable_platforms: frozenset[int] = frozenset()


def valid_mob_id(value):
    """地图/感知均使用七位ASCII编号；未知值不猜测、不补零。"""
    return value if isinstance(value, str) and len(value) == 7 and value.isascii() and value.isdecimal() else None


def load_spawns(map_doc, graph, cfg):
    footholds = {s.id: p.id for p in graph.platforms.values() for s in p.segments}
    result = []
    for i, life in enumerate(l for l in map_doc.get('life', []) if l.get('type') == 'm'):
        x, cy = life.get('x'), life.get('cy', life.get('y'))
        if not finite_position((x, cy)):
            raise ValueError(f'出生点 {i} 世界坐标无效')
        pid = footholds.get(life.get('fh'))
        if pid is None:
            p = graph.platform_below(x, cy, tolerance=cfg['combat']['platform_tolerance_px'])
            pid = p.id if p else None
        if pid is None:
            raise ValueError(f'出生点 {i} 无法归属平台')
        zone = (life.get('rx0', x), life.get('rx1', x))
        if not finite_position(zone) or zone[0] > zone[1]:
            raise ValueError(f'出生点 {i} 活动区无效')
        result.append(SpawnPoint(i, pid, float(x), float(cy), tuple(map(float, zone)),
                                 valid_mob_id(life.get('id'))))
    return result


def _positions(lo, hi, step):
    if lo > hi:
        return []
    return [lo+i*step for i in range(int(math.floor((hi-lo)/step))+1)] + [hi]


def _safe_interval(platform, cfg):
    margin = cfg['motion']['edge_margin']
    return platform.x_min+margin, platform.x_max-margin


def _safe_anchor(x, platform, graph, cfg):
    lo, hi = _safe_interval(platform, cfg)
    clearance = cfg['motion']['rope_clear_px']+cfg['motion']['walk_tolerance']
    candidates = rope_safe_positions([x], platform, graph, cfg)
    # 既有函数无安全候选时返回原位置；工作点构建不能接受这个兜底。
    tops = [r.x for r in graph.ropes if platform.surface_y_at(r.x) is not None
            and abs(platform.surface_y_at(r.x)-r.y1) <= cfg['combat']['platform_tolerance_px']]
    candidates = [cx for cx in candidates if lo <= cx <= hi
                  and all(abs(cx-rx) >= clearance for rx in tops)]
    return min(candidates, key=lambda cx: (abs(cx-x), cx)) if candidates else None


def _signature(spawns, graph, cfg):
    return hashlib.sha256(json.dumps({
        'route_version': 7, 'spawns': [asdict(s) for s in spawns], 'graph': asdict(graph),
        'sites': cfg['sites'], 'skill': selected_skill(cfg),
        'inset': cfg['combat']['attack_range_margin_px'],
        'platform_tolerance': cfg['combat']['platform_tolerance_px'],
        'motion': {k: cfg['motion'][k] for k in ('edge_margin', 'rope_clear_px', 'walk_tolerance')},
    }, sort_keys=True).encode()).hexdigest()


def build_sites(spawns, graph, cfg, cache_path=None):
    signature = _signature(spawns, graph, cfg)
    path = Path(cache_path) if cache_path else None
    if path and path.exists():
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if doc['signature'] == signature:
                return [WorkSite(**dict(s, window=tuple(s['window']), hittable=frozenset(s['hittable']),
                                       hittable_platforms=frozenset(s['hittable_platforms']))) for s in doc['sites']]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    step = float(cfg['sites']['sample_step_px'])
    leash = float(cfg['sites']['leash_px'])
    if not math.isfinite(step) or step <= 0 or not math.isfinite(leash) or leash < 0:
        raise ValueError('工作点采样步长与拴绳半径无效')
    skill, inset = selected_skill(cfg), cfg['combat']['attack_range_margin_px']
    # 第十一轮怪框中位尺寸，只用于静态出生坐标的集合覆盖。
    boxes = [(s.id, {'world_bbox': [s.x-31., s.cy-51.4, 62., 51.4]}) for s in spawns]
    candidates = []
    for p in graph.platforms.values():
        lo, hi = _safe_interval(p, cfg)
        stands = [(x, frozenset(i for i, box in boxes
                               if coverage_at([box], x, p.surface_y_at(x), skill, inset)))
                  for x in _positions(lo, hi, step)]
        anchors = {_safe_anchor(x, p, graph, cfg) for x in _positions(lo, hi, step*2)}
        for anchor in sorted(x for x in anchors if x is not None):
            window = max(lo, anchor-leash), min(hi, anchor+leash)
            hittable = frozenset().union(*(hits for x, hits in stands if window[0] <= x <= window[1]))
            if hittable:
                candidates.append((p.id, anchor, window, hittable))
    left, sites = {s.id for s in spawns}, []
    by_id = {s.id: s for s in spawns}
    while left:
        best = max(candidates, key=lambda row: len(row[3] & left), default=None)
        if best is None or not best[3] & left:
            raise ValueError(f'工作点无法覆盖出生点 {sorted(left)}')
        pid, anchor, window, hittable = best
        sites.append(WorkSite(len(sites), pid, anchor, window, hittable,
                              frozenset(by_id[i].platform_id for i in hittable)))
        left -= hittable
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [dict(asdict(s), hittable=sorted(s.hittable), hittable_platforms=sorted(s.hittable_platforms))
                for s in sites]
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'signature': signature, 'route_version': 7, 'sites': rows},
                                        ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    return sites


def leash_filter(mobs, site, graph, cfg):
    result = []
    platform = graph.platforms.get(site.platform_id)
    if platform is None:
        return result
    xs = _positions(*site.window, float(cfg['sites']['sample_step_px']))
    skill, inset = selected_skill(cfg), cfg['combat']['attack_range_margin_px']
    for mob in mobs:
        if (mob.get('fresh') is not True or str(mob.get('action', '')).startswith('die')
                or not finite_position(mob.get('world')) or not isinstance(mob.get('track_id'), int)):
            continue
        pid = mob_platform(mob, graph, cfg['combat']['platform_tolerance_px'])
        if mob.get('in_range') or (pid == site.platform_id and site.window[0] <= mob['world'][0] <= site.window[1]):
            result.append(mob)
        elif pid != site.platform_id and pid in site.hittable_platforms and any(
                coverage_at([mob], x, platform.surface_y_at(x), skill, inset) for x in xs):
            result.append(mob)
    return result
