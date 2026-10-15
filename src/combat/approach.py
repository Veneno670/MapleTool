"""生成 M3 动作请求；在目标附近选择按当前技能最多覆盖目标的安全站位。"""
from src.common.skills import selected_skill
from src.combat.models import CombatAction
from src.combat.targeting import live_mobs, candidate_positions, coverage_at


def rope_safe_positions(xs, platform, graph, cfg):
    gap = cfg['motion']['rope_clear_px']
    tolerance = cfg['combat']['platform_tolerance_px']
    tops = [r.x for r in graph.ropes if platform.surface_y_at(r.x) is not None
            and abs(platform.surface_y_at(r.x)-r.y1) <= tolerance]
    lo, hi = platform.x_min+cfg['motion']['edge_margin'], platform.x_max-cfg['motion']['edge_margin']
    clearance = gap+cfg['motion']['walk_tolerance']
    candidates = list(xs)+[r+d for r in tops if any(abs(cx-r) < clearance for cx in xs)
                          for d in (-clearance, clearance)]
    safe = [x for x in candidates if lo <= x <= hi and all(abs(x-r) >= clearance for r in tops)]
    return safe or list(xs)


def cast_reposition_x(perception, graph, cfg):
    # 绳顶名牌遮挡会使 M4 长时间失效，不能在此抢占移动并停住。
    pose = perception.get('pose', {})
    platform = graph.platforms.get(pose.get('platform'))
    if platform is None or pose.get('rope') is not None:
        return None
    x = pose['x']; gap = cfg['motion']['rope_clear_px']
    tops = [r.x for r in graph.ropes if platform.surface_y_at(r.x) is not None
            and abs(platform.surface_y_at(r.x)-r.y1) <= cfg['combat']['platform_tolerance_px']]
    if all(abs(x-r) >= gap for r in tops):
        return None
    candidates = rope_safe_positions([x], platform, graph, cfg)
    safe = [cx for cx in candidates if all(abs(cx-r) >= gap for r in tops)]
    if not safe:
        return None
    mobs = live_mobs(perception)
    return min(safe, key=lambda cx: (-coverage_at(mobs, cx, platform.surface_y_at(cx),
                      selected_skill(cfg), 0), abs(cx-x)))


def plan_approach(perception, target, graph, cfg):
    platform = graph.platforms[target.platform_id]
    combat, skill = cfg['combat'], selected_skill(cfg)
    x = target.world_pos[0]
    candidates = rope_safe_positions(candidate_positions(x, platform, cfg), platform, graph, cfg)
    mobs = live_mobs(perception)
    inset = combat['attack_range_margin_px']

    def coverage(cx):
        return coverage_at(mobs, cx, platform.surface_y_at(cx), skill, inset)

    best = min(candidates, key=lambda cx: (-coverage(cx), abs(cx-perception['pose']['x']), abs(cx-x)))
    kind = 'walk' if perception['pose'].get('platform') == target.platform_id else 'navigate'
    return CombatAction(kind, target.platform_id, best, target.track_id, combat['approach_timeout_s'])
