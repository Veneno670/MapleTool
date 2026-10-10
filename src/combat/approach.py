"""生成 M3 动作请求；在目标附近选择最多覆盖六只的安全站位。"""
from src.combat.models import CombatAction
from src.combat.targeting import live_mobs, finite_position


def plan_approach(perception, target, graph, cfg):
    platform = graph.platforms[target.platform_id]
    combat, skill = cfg['combat'], cfg['skills']['thunderbolt']
    x = target.world_pos[0]
    offset = combat['approach_offset_px']
    margin = cfg['motion']['edge_margin']
    lo, hi = platform.x_min + margin, platform.x_max - margin
    candidates = [max(lo, min(hi, x+d)) if lo <= hi else (lo+hi)/2
                  for d in (-offset, 0, offset)]
    mobs = live_mobs(perception)
    lt, rb = skill['range']['lt'], skill['range']['rb']
    ox, oy = skill['origin_offset']
    inset = combat['attack_range_margin_px']

    def coverage(cx):
        cy = platform.surface_y_at(cx)
        if cy is None:
            return 0
        count = 0
        for m in mobs:
            box = m.get('world_bbox')
            if not box or len(box) != 4 or not finite_position(box[:2]) or not finite_position(box[2:]):
                continue
            bx, by, bw, bh = box
            if (bw > 0 and bh > 0 and bx < cx+ox+rb[0]-inset and bx+bw > cx+ox+lt[0]+inset
                    and by < cy+oy+rb[1]-inset and by+bh > cy+oy+lt[1]+inset):
                count += 1
        return min(count, int(skill['mob_count']))

    best = min(candidates, key=lambda cx: (-coverage(cx), abs(cx-perception['pose']['x']), abs(cx-x)))
    kind = 'walk' if perception['pose'].get('platform') == target.platform_id else 'navigate'
    return CombatAction(kind, target.platform_id, best, target.track_id, combat['approach_timeout_s'])
