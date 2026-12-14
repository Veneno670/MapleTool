"""生成绳顶安全避让站位；在目标附近选择按当前技能最多覆盖目标的安全站位。"""
from src.common.skills import selected_skill
from src.combat.targeting import live_mobs, coverage_at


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
