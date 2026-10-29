"""地图出生点加载与安全站位；几何可打集合不代表真实命中或确认清空。"""
from dataclasses import dataclass

from src.combat.approach import rope_safe_positions
from src.combat.targeting import finite_position


@dataclass(frozen=True)
class SpawnPoint:
    id: int
    platform_id: int
    x: float
    cy: float
    zone: tuple[float, float]
    mob_id: str | None = None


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


