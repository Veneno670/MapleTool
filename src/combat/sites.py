"""地图出生点加载与安全站位；几何可打集合不代表真实命中或确认清空。"""
from dataclasses import dataclass
import json
from pathlib import Path

from src.combat.approach import rope_safe_positions
from src.combat.targeting import finite_position

_DEFAULT_LEVELS_PATH = Path(__file__).resolve().parents[2] / 'data' / 'mobs' / 'levels.json'
_LEVELS_CACHE: dict[Path, tuple[int, dict[str, int]]] = {}
_DEFAULT_ATTACKS_PATH = Path(__file__).resolve().parents[2] / 'data' / 'mobs' / 'attacks.json'
_ATTACKS_CACHE: dict[Path, tuple[int, dict[str, dict]]] = {}


def load_mob_attacks(path: Path | None = None) -> dict[str, dict]:
    """读取本地怪物攻击方式与射程表（data/mobs/attacks.json）；按文件修改时间缓存，缺失时返回空表。"""
    target = Path(path).resolve() if path is not None else _DEFAULT_ATTACKS_PATH
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        _ATTACKS_CACHE.pop(target, None)
        return {}
    cached = _ATTACKS_CACHE.get(target)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        raw = json.loads(target.read_text(encoding='utf-8'))
        table = raw.get('mobs', raw) if isinstance(raw, dict) else {}
        attacks = {
            str(k): v
            for k, v in table.items()
            if valid_mob_id(str(k)) and isinstance(v, dict)
        } if isinstance(table, dict) else {}
    except (OSError, ValueError, TypeError):
        attacks = {}
    _ATTACKS_CACHE[target] = (mtime, attacks)
    return attacks


def mob_attack_range(mob_id: str | None, attacks: dict[str, dict] | None = None) -> float:
    """怪物最大横向攻击射程（像素）；无攻击技能的纯近战怪返回 0。"""
    if not mob_id:
        return 0.0
    table = load_mob_attacks() if attacks is None else attacks
    row = table.get(str(mob_id))
    if not isinstance(row, dict):
        return 0.0
    rng = row.get('max_range_px')
    try:
        v = float(rng)
        return v if v > 0.0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def is_long_range_mob(mob_id: str | None, skill_reach: float, attacks: dict[str, dict] | None = None) -> bool:
    """判断怪物是否属于“手比当前技能长”的远程/长手怪（能在我技能范围外打到我、不会老实走进来）。"""
    if not mob_id:
        return False
    table = load_mob_attacks() if attacks is None else attacks
    row = table.get(str(mob_id))
    if not isinstance(row, dict):
        return False
    rng = mob_attack_range(mob_id, table)
    reach = max(0.0, float(skill_reach))
    return rng > reach or (bool(row.get('ranged')) and rng >= max(120.0, reach - 10.0))


def load_mob_levels(path: Path | None = None) -> dict[str, int]:
    """读取本地怪物等级表（data/mobs/levels.json）；按文件修改时间缓存，缺失时返回空表。"""
    target = Path(path).resolve() if path is not None else _DEFAULT_LEVELS_PATH
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        _LEVELS_CACHE.pop(target, None)
        return {}
    cached = _LEVELS_CACHE.get(target)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        raw = json.loads(target.read_text(encoding='utf-8'))
        table = raw.get('levels', raw) if isinstance(raw, dict) else {}
        levels = {
            str(k): int(v)
            for k, v in table.items()
            if valid_mob_id(str(k)) and isinstance(v, (int, float)) and not isinstance(v, bool)
        } if isinstance(table, dict) else {}
    except (OSError, ValueError, TypeError):
        levels = {}
    _LEVELS_CACHE[target] = (mtime, levels)
    return levels


def spawn_level_pairs(spawns, mob_levels: dict[str, int] | None = None) -> dict[int, list[tuple[float, int | None]]]:
    """按平台汇总出生点 (x, level)；查不到等级时记 None。"""
    levels = load_mob_levels() if mob_levels is None else mob_levels
    result: dict[int, list[tuple[float, int | None]]] = {}
    for s in spawns:
        lvl = levels.get(s.mob_id) if s.mob_id else None
        result.setdefault(s.platform_id, []).append((float(s.x), lvl))
    return result


def filter_highest_level_xs(entries) -> list[float]:
    """只保留最高等级怪物的刷新点 x；存在未知等级或空列表时回退为全部刷新点。"""
    items = list(entries or ())
    if not items:
        return []
    if all(lvl is not None for _, lvl in items):
        top = max(lvl for _, lvl in items)
        return [float(x) for x, lvl in items if lvl == top]
    return [float(x) for x, _ in items]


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


