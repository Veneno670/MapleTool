"""范围优先、最近且可达；死亡动画额外过滤，处理 F55。"""
from src.common.skills import selected_skill
import math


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
            if m.get('fresh') is True and m.get('attack_ready', True) and not str(m.get('action', '')).startswith('die')
            and finite_position(m.get('world')) and isinstance(m.get('track_id'), int)]


def attack_targets(perception, cfg=None):
    """值得出手 / 接着按住技能的活怪：live_mobs 去掉已进入松键确认窗口的将死怪。
    - release_on_empty_bar（默认关闭）：头顶已清空血条、等确认死亡的怪；
    - release_on_die_vanish（默认开启）：亲眼见过死亡动作且已从画面消失满 die_release_vanish_s 的怪。
    击杀统计、追怪、防丢残怪等仍用 live_mobs；若误报后怪重新露头，track 立即清除标记并恢复为目标。"""
    mobs = live_mobs(perception)
    combat = (cfg.get('combat') or {}) if cfg is not None else {}
    release_empty = bool(combat.get('release_on_empty_bar', False))
    release_die_vanish = bool(combat.get('release_on_die_vanish', True))
    if not release_empty and not release_die_vanish:
        return mobs
    return [m for m in mobs
            if not (release_empty and m.get('hp_empty'))
            and not (release_die_vanish and m.get('die_vanished'))]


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


def coverage_at(mobs, x, y, skill, inset, facing=None, *, mode='overlap', hold_hysteresis_px=0.0):
    from src.common.skills import attack_bounds, mob_intersects
    if y is None:
        return 0
    directions = (facing,) if facing else (('left', 'right') if skill.get('needs_facing') else ('right',))
    bounds = [attack_bounds(skill, d, inset) for d in directions]
    counts = [sum(mob_intersects(m.get('world_bbox'), box, x, y,
                                 m.get('min_overlap_area', 0), mode=mode,
                                 foot_x=(float(m['world'][0]) if m.get('world') else None),
                                 hold_hysteresis_px=hold_hysteresis_px) for m in mobs
                  if m.get('attack_ready', True)) for box in bounds]
    return min(max(counts, default=0), int(skill['mob_count']))
