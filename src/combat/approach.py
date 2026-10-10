"""生成 M3 动作请求；在目标附近选择最多覆盖六只的安全站位。"""
from src.combat.models import CombatAction
from src.combat.targeting import live_mobs, candidate_positions, coverage_at


def plan_approach(perception, target, graph, cfg):
    platform = graph.platforms[target.platform_id]
    combat, skill = cfg['combat'], cfg['skills']['thunderbolt']
    x = target.world_pos[0]
    candidates = candidate_positions(x, platform, cfg)
    mobs = live_mobs(perception)
    inset = combat['attack_range_margin_px']

    def coverage(cx):
        return coverage_at(mobs, cx, platform.surface_y_at(cx), skill, inset)

    best = min(candidates, key=lambda cx: (-coverage(cx), abs(cx-perception['pose']['x']), abs(cx-x)))
    kind = 'walk' if perception['pose'].get('platform') == target.platform_id else 'navigate'
    return CombatAction(kind, target.platform_id, best, target.track_id, combat['approach_timeout_s'])
