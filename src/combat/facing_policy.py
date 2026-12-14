"""对称群攻（如冰咆哮）的静止起手控向策略：按距离预测击退/吸引落点，防推出框与防撞身。

纯策略模块，不发送按键、不依赖视觉图像或上层模块。
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from src.common.skills import horizontal_reach

KNOCKBACK_FACING_DEFAULTS = {
    'enabled': True,
    'step_px': 21.0,
    'default_hits': 4.0,
    'pull_hits': 5.0,
    'pull_margin_px': 20.0,
    'approach_lead_s': 0.45,
    'max_approach_px': 65.0,
    'max_mob_speed': 220.0,
    'min_vel_track_age_s': 0.2,
    'collision_px': 60.0,
    'center_deadzone_px': 15.0,
    'same_layer_y_px': 55.0,
    'outer_slack_px': 5.0,
    'cliff_danger_px': 220.0,
    'cliff_collision_mult': 2.0,
    'push_out_weight': 1.0,
    'collision_weight': 2.5,
    'cross_body_penalty': 120.0,
    'min_gain': 32.0,
    'turn_cooldown_s': 2.2,
    'avoid_collision_cooldown_s': 0.8,
    'post_hold_turn_safe_s': 0.82,
    'post_hold_min_s': 0.30,
    'pull_far_skip_prob': 0.18,
    'turn_after_move_ms': 115.0,
    'turn_after_teleport_ms': 165.0,
    'turn_to_cast_ms': 80.0,
    'mid_hold_break_enabled': True,
    'mid_hold_break_px': 110.0,
    'mid_hold_break_min_s': 0.35,
    'mid_hold_break_cooldown_s': 2.0,
    'mid_hold_break_min_gain': 32.0,
}


@dataclass(frozen=True)
class PlatformContext:
    """当前站立平台的几何与高危跌落边信息，用于墙端截断与悬崖防内吸。"""
    x_min: float | None = None
    x_max: float | None = None
    cliff_sides: frozenset[str] = frozenset()


@dataclass(frozen=True)
class FacingDecision:
    """起手控向结果：采用朝向、是否需要转身、主原因与两侧惩罚值。"""
    facing: str
    current: str
    should_turn: bool
    reason: str
    penalties: dict[str, float]
    collision_gain: float = 0.0


def _is_finite_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def effective_facing(perception, driver_facing) -> str:
    """结合同帧视觉朝向与按键朝向；视觉快照过期或与按键版本不一致时退回按键朝向。"""
    fallback = driver_facing if driver_facing in ('left', 'right') else 'right'
    fdiag = (((perception or {}).get('self') or {}).get('diag') or {}).get('facing') or {}
    fused = fdiag.get('fused')
    snap_key = fdiag.get('key')
    if fused in ('left', 'right') and (snap_key is None or snap_key == driver_facing):
        return fused
    return fallback


def platform_context_from_graph(graph, pid, route_platforms=(), merged_platforms=()) -> PlatformContext | None:
    """从拓扑图提取当前平台端点及掉下去会离开安全路线集合的高危跌落侧。"""
    if graph is None or not isinstance(pid, int) or isinstance(pid, bool):
        return None
    platform = graph.platforms.get(pid)
    if platform is None:
        return None
    safe = set(route_platforms) | set(merged_platforms) | {pid}
    cliffs = set()
    for side in ('left', 'right'):
        offs = [e for e in graph.out_edges(pid) if e.action == 'walk_off' and e.direction == side]
        if offs and any(e.target not in safe for e in offs):
            cliffs.add(side)
    return PlatformContext(float(platform.x_min), float(platform.x_max), frozenset(cliffs))


def _approach_toward_player(mob, rel: float, opts: dict, now: float | None) -> float:
    """估计向人物靠近的怪在首发射中冻结前的提前接近量；不可信或背向移动返回 0。"""
    v = mob.get('velocity') if isinstance(mob, dict) else None
    if not (isinstance(v, (list, tuple)) and len(v) >= 1 and _is_finite_num(v[0])):
        return 0.0
    vx = float(v[0])
    if abs(vx) > float(opts['max_mob_speed']):
        return 0.0
    first = mob.get('first_seen')
    if _is_finite_num(now) and _is_finite_num(first) and (float(now) - float(first)) < float(opts['min_vel_track_age_s']):
        return 0.0
    if rel * vx >= 0.0:
        return 0.0
    return min(float(opts['max_approach_px']), abs(vx) * float(opts['approach_lead_s']))


def choose_knockback_facing(mobs, pose, skill, current_facing, cfg=None, *,
                            platform: PlatformContext | None = None, now: float | None = None) -> FacingDecision:
    """评估朝左/朝右两边的预计击退/吸引惩罚，仅在反向明显更优时建议转身。"""
    current = current_facing if current_facing in ('left', 'right') else 'right'
    other = 'left' if current == 'right' else 'right'
    opts = {**KNOCKBACK_FACING_DEFAULTS, **(cfg or {})}
    if not pose or not mobs:
        return FacingDecision(current, current, False, 'keep', {'left': 0.0, 'right': 0.0})
    raw_px, raw_py = pose.get('x'), pose.get('feet_y')
    if not (_is_finite_num(raw_px) and _is_finite_num(raw_py)):
        return FacingDecision(current, current, False, 'keep', {'left': 0.0, 'right': 0.0})
    px, py = float(raw_px), float(raw_py)
    reach = float(horizontal_reach(skill))
    if not math.isfinite(reach) or reach <= 0.0:
        return FacingDecision(current, current, False, 'keep', {'left': 0.0, 'right': 0.0})

    valid_mobs = []
    for m in mobs:
        w = m.get('world') if isinstance(m, dict) else None
        if isinstance(w, (list, tuple)) and len(w) >= 2 and _is_finite_num(w[0]) and _is_finite_num(w[1]):
            valid_mobs.append(m)
    if not valid_mobs:
        return FacingDecision(current, current, False, 'keep', {'left': 0.0, 'right': 0.0})
    limit = int(skill.get('mob_count', 6))
    valid_mobs.sort(key=lambda m: (abs(float(m['world'][0]) - px), m.get('track_id', 0)))
    selected = valid_mobs[:limit]

    eff_reach = reach + float(opts['outer_slack_px'])
    step_px = max(0.0, float(opts['step_px']))
    default_hits = max(1.0, float(opts['default_hits']))
    pull_hits = max(1.0, float(opts['pull_hits']))
    pull_margin = max(0.0, float(opts['pull_margin_px']))
    collision_px = max(0.0, float(opts['collision_px']))
    deadzone = max(0.0, float(opts['center_deadzone_px']))
    same_y = max(0.0, float(opts['same_layer_y_px']))
    cliff_danger = max(0.0, float(opts['cliff_danger_px']))
    cliff_mult = max(1.0, float(opts['cliff_collision_mult']))
    w_out = float(opts['push_out_weight'])
    w_col = float(opts['collision_weight'])
    cross_pen = float(opts['cross_body_penalty'])
    min_gain = float(opts['min_gain'])

    near_left_cliff = (platform is not None and 'left' in platform.cliff_sides
                       and platform.x_min is not None and (px - platform.x_min) < cliff_danger)
    near_right_cliff = (platform is not None and 'right' in platform.cliff_sides
                        and platform.x_max is not None and (platform.x_max - px) < cliff_danger)

    def _eval(direction: str) -> tuple[float, float, float]:
        sgn = 1.0 if direction == 'right' else -1.0
        out_p = 0.0
        col_p = 0.0
        for m in selected:
            mx, my = float(m['world'][0]), float(m['world'][1])
            rel = mx - px
            if abs(rel) <= deadzone:
                continue
            same_layer = abs(my - py) <= same_y
            approach = _approach_toward_player(m, rel, opts, now)
            eff_approach = min(approach, max(0.0, abs(rel) - 1.0))
            mx_eff = mx - math.copysign(eff_approach, rel)
            rel_eff = mx_eff - px
            is_pull = rel * sgn < 0
            base_hits = pull_hits if is_pull else default_hits
            hp = m.get('hp_ratio')
            has_hp = _is_finite_num(hp) and 0.0 < float(hp) <= 1.0
            hits = max(1.0, min(base_hits, float(hp) * base_hits)) if has_hp else base_hits
            unhit = (not has_hp) or float(hp) >= 0.98
            extra_margin = pull_margin if (is_pull and same_layer and unhit) else 0.0
            shift = hits * step_px + extra_margin
            x_end = mx_eff + sgn * shift
            if (same_layer and platform is not None and platform.x_min is not None
                    and platform.x_max is not None and platform.x_max > platform.x_min):
                pad = min(20.0, (platform.x_max - platform.x_min) / 4.0)
                lo = min(mx_eff, platform.x_min + pad)
                hi = max(mx_eff, platform.x_max - pad)
                x_end = min(max(x_end, lo), hi)
            rel_end = x_end - px
            if abs(rel_end) > eff_reach and abs(rel_end) > abs(rel_eff):
                layer_w = 1.0 if same_layer else 0.5
                out_p += layer_w * w_out * (abs(rel_end) - eff_reach)
            if same_layer and is_pull:
                c_pen = 0.0
                if rel * rel_end <= 0:
                    c_pen = cross_pen + w_col * collision_px
                elif abs(rel_end) < collision_px:
                    c_pen = w_col * (collision_px - abs(rel_end))
                if c_pen > 0.0:
                    if (near_left_cliff and rel > 0) or (near_right_cliff and rel < 0):
                        c_pen *= cliff_mult
                    col_p += c_pen
        return out_p + col_p, out_p, col_p

    evals = {'left': _eval('left'), 'right': _eval('right')}
    cur_tot, cur_out, cur_col = evals[current]
    oth_tot, oth_out, oth_col = evals[other]
    gain_col = cur_col - oth_col
    penalties = {'left': round(evals['left'][0], 1), 'right': round(evals['right'][0], 1)}

    if cur_tot - oth_tot >= min_gain:
        gain_out = cur_out - oth_out
        if gain_col > 0.0 and gain_out > 0.0:
            reason = 'mixed'
        elif gain_col >= gain_out:
            reason = 'avoid_collision'
        else:
            reason = 'pull_far'
        return FacingDecision(other, current, True, reason, penalties, collision_gain=gain_col)
    return FacingDecision(current, current, False, 'keep', penalties, collision_gain=gain_col)


def should_break_hold_for_rear_collision(mobs, pose, skill, current_facing, cfg=None, *,
                                         platform: PlatformContext | None = None,
                                         now: float | None = None) -> bool:
    """长按中途背后同层活怪逼近危险区且翻面能净减撞身风险时返回 True。"""
    opts = {**KNOCKBACK_FACING_DEFAULTS, **(cfg or {})}
    if (not opts.get('enabled', True) or not opts.get('mid_hold_break_enabled', True)
            or not pose or not mobs or skill.get('needs_facing')):
        return False
    raw_px, raw_py = pose.get('x'), pose.get('feet_y')
    if not (_is_finite_num(raw_px) and _is_finite_num(raw_py)):
        return False
    break_px = float(opts['mid_hold_break_px'])
    if break_px <= 0.0:
        return False
    px, py = float(raw_px), float(raw_py)
    current = current_facing if current_facing in ('left', 'right') else 'right'
    sgn = 1.0 if current == 'right' else -1.0
    deadzone = max(0.0, float(opts['center_deadzone_px']))
    same_y = max(0.0, float(opts['same_layer_y_px']))

    has_rear_danger = False
    for m in mobs:
        w = m.get('world') if isinstance(m, dict) else None
        if not (isinstance(w, (list, tuple)) and len(w) >= 2 and _is_finite_num(w[0]) and _is_finite_num(w[1])):
            continue
        mx, my = float(w[0]), float(w[1])
        rel = mx - px
        if abs(my - py) > same_y or rel * sgn >= 0.0 or abs(rel) <= deadzone:
            continue
        if abs(rel) - _approach_toward_player(m, rel, opts, now) <= break_px:
            has_rear_danger = True
            break
    if not has_rear_danger:
        return False

    decision = choose_knockback_facing(mobs, pose, skill, current, opts, platform=platform, now=now)
    return bool(
        decision.should_turn
        and decision.reason in ('avoid_collision', 'mixed')
        and decision.collision_gain >= float(opts['mid_hold_break_min_gain'])
    )
