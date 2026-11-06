"""攻击盲区（贴身打不到，如双飞斩身前 65px 才开始找怪）的纯函数决策：不按键、不读画面。

只对飞侠系、弓箭手系且主攻技能确实有近端空档时启用（魔法师等对称范围技能没有盲区）。

1. 选朝向时先打「快走进盲区」的怪：迎面走来的那只先清掉，免得它贴身后打不到。
2. 能打的怪一只都没有、同一层有怪卡在盲区里时，比两种做法谁更快：
   - wait：怪在走，等它从另一侧走出盲区（怪会穿过角色）；
   - step：按角色实际走速退一步拉开距离（背后没地方就穿过怪走到另一边）。
   飞侠闪避高、贴身的怪多半撞不开人，所以不能指望被撞开。
"""
from __future__ import annotations

import math

from src.combat.chase import mob_velocity
from src.combat.targeting import live_mobs
from src.common.jobs import BLIND_ZONE_FAMILIES, character_family
from src.common.skills import hit_bounds, intersects, near_gap, perception_inset, selected_skill

DEFAULTS = {'enabled': True, 'clear_px': 20., 'min_speed': 20., 'same_level_px': 40., 'hold_s': 2.,
            'start_s': .15, 'step_margin_px': 10.}


def blind_settings(cfg):
    return {**DEFAULTS, **(cfg.get('combat', {}).get('blind_zone') or {})}


def blind_zone_enabled(cfg, skill=None):
    skill = selected_skill(cfg) if skill is None else skill
    return (bool(blind_settings(cfg)['enabled']) and character_family(cfg, skill) in BLIND_ZONE_FAMILIES
            and near_gap(skill) > 0)


def clear_distance(skill, cfg):
    """怪的中心离人多远才算走出盲区、打得到（近端空档 + 重叠面积需要的余量）。"""
    return near_gap(skill)+float(blind_settings(cfg)['clear_px'])


def approach_eta(mob, x, now, cfg, skill):
    """这只怪还要多久走进盲区；不是迎面走来（或速度不可信）返回 inf。"""
    try:
        dx = float(mob['world'][0])-float(x)
    except (KeyError, TypeError, ValueError, IndexError):
        return math.inf
    closing = -mob_velocity(mob, now, cfg)*math.copysign(1., dx)
    if closing < float(blind_settings(cfg)['min_speed']):
        return math.inf
    return max(0., abs(dx)-clear_distance(skill, cfg))/closing


def _hittable(mob, skill, inset, x, y):
    for direction in ('left', 'right'):
        bounds = hit_bounds(skill, direction, inset if inset != (0., 0.) else None)
        if bounds is not None and intersects(mob.get('world_bbox'), bounds, x, y, mob.get('min_overlap_area', 0)):
            return True
    return False


def plan_blind(perception, bounds, cfg, *, now, dead=()):
    """返回本拍的盲区决策 dict（action 为 'wait' / 'step'），没有要处理的盲区怪返回 None。

    bounds：本平台允许站的区间（与追怪同一个），退步落点不出这个区间。
    """
    skill = selected_skill(cfg)
    opts = blind_settings(cfg)
    pose = (perception or {}).get('pose', {})
    inset = perception_inset(perception)
    mobs = [m for m in live_mobs(perception) if m['track_id'] not in dead and m.get('world_bbox')]
    if inset is None or not mobs:
        return None
    x, y = float(pose['x']), float(pose['feet_y'])
    if any(_hittable(m, skill, inset, x, y) for m in mobs):
        return None                      # 还有能打的怪：先打它们，盲区的怪等会再说
    gap, clear = near_gap(skill), clear_distance(skill, cfg)
    blind = []
    for m in mobs:
        bx, _, bw, _ = m['world_bbox']
        dx = float(m['world'][0])-x
        # 同一层、身体压在左右两个空档里（含跟人重叠）才算盲区；更远或别的层的怪交给追怪
        if (abs(float(m['world'][1])-y) <= float(opts['same_level_px'])
                and bx < x+gap and bx+bw > x-gap):
            blind.append((abs(dx), m, dx))
    if not blind:
        return None
    _, mob, dx = min(blind, key=lambda item: (item[0], item[1]['track_id']))
    vx = mob_velocity(mob, now, cfg)
    speed = float(cfg['physics']['walk_speed'])
    turn = float(cfg['combat'].get('facing_tap_ms', 30))/1000
    latency = float(cfg.get('motion', {}).get('input_latency_ms', 50))/1000
    # 等它穿过：沿怪的走向，中心从现在的位置走到另一侧 clear 处
    wait_eta = math.inf
    if abs(vx) >= float(opts['min_speed']):
        along = dx*math.copysign(1., vx)
        wait_eta = max(0., clear-along)/abs(vx)
    # 退一步：往怪的反方向；背后没地方就穿过怪走到另一边（怪撞不开飞侠，穿得过去）
    away = -1. if dx > 0 else 1. if dx < 0 else (1. if x <= sum(bounds)/2 else -1.)
    left, right = (float(v) for v in bounds)
    step = None
    for side, goal in ((away, x+away*(clear-abs(dx)+float(opts['step_margin_px']))),
                       (-away, float(mob['world'][0])-away*(clear+float(opts['step_margin_px'])))):
        if left <= goal <= right:
            step = (side, goal, 'away' if side == away else 'through')
            break
    step_eta = (math.inf if step is None else
                abs(step[1]-x)/speed+float(opts['start_s'])+turn+latency)
    if not math.isfinite(wait_eta) and step is None:
        return None
    action = 'wait' if wait_eta <= step_eta else 'step'
    return {'action': action, 'track_id': mob['track_id'], 'dx': round(dx, 1), 'vx': round(vx, 1),
            'wait_eta_s': None if not math.isfinite(wait_eta) else round(wait_eta, 2),
            'step_eta_s': None if not math.isfinite(step_eta) else round(step_eta, 2),
            'goal_x': None if action != 'step' else round(step[1], 1),
            'step_kind': None if action != 'step' else step[2]}
