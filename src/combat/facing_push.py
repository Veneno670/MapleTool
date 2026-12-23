"""无朝向限制 AOE 技能（如冰咆哮）的 ±21px 推拉面向优化（2026-12-20 P13 实测）。

实测结论（211042200 P13，46 次干净冰冻位移）：
- 冰咆哮每命中一发，固定沿「人物当前面朝方向」把怪物平移约 21px（正面推远 ~21px，背面吸近 ~21px）。
- 人物静止被撞飞中位 75px、最大 89px。

因此对 needs_facing=False 的对称技能，通过 1 步推拉物理模拟在开打前或按住连打中按需转身，可以：
1. 悬崖救命：贴近高成本悬崖时绝不背对平台内侧怪放技能（防把怪吸到脸上撞下悬崖）；
2. 防贴脸撞飞：避免继续把已经很近（<78px）的背后怪吸到脸贴脸；
3. 防远程怪推脱框：多血远程怪在技能外缘（>175px）时转身背对它，把怪拉回技能腹地连冻到死，减少追击和被反手喷火。
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from src.combat.sites import is_long_range_mob, load_mob_attacks
from src.combat.targeting import live_mobs
from src.common.skills import horizontal_reach, selected_skill


@dataclass(frozen=True)
class FacingDecision:
    direction: str          # 'left' | 'right'
    reason: str             # 'cliff_protect' | 'avoid_suck_bump' | 'keep_ranged_in' | 'pull_ranged_in'
    gain: float             # 相比当前朝向降低的风险分值
    current_risk: float
    chosen_risk: float
    urgent: bool = False    # 悬崖救命时跳过较长按住冷却


def push_facing_settings(cfg: dict) -> dict:
    raw = (cfg.get('combat') or {}).get('push_facing') or {}
    return {
        'enabled': bool(raw.get('enabled', True)),
        'push_px': float(raw.get('push_px', 21.0)),
        'cliff_danger_px': float(raw.get('cliff_danger_px', 135.0)),
        'face_danger_px': float(raw.get('face_danger_px', 78.0)),
        'push_out_margin_px': float(raw.get('push_out_margin_px', 25.0)),
        'pull_start_px': float(raw.get('pull_start_px', 125.0)),
        'start_threshold': float(raw.get('start_threshold', 180.0)),
        'hold_threshold': float(raw.get('hold_threshold', 380.0)),
        'turn_cooldown_s': float(raw.get('turn_cooldown_s', 2.5)),
        'turn_cooldown_range_s': raw.get('turn_cooldown_range_s'),
        'hold_turn_cooldown_s': float(raw.get('hold_turn_cooldown_s', 4.5)),
        'hold_turn_cooldown_range_s': raw.get('hold_turn_cooldown_range_s'),
        'hold_min_s': float(raw.get('hold_min_s', 1.25)),
        'hold_min_range_s': raw.get('hold_min_range_s'),
        'urgent_hold_min_range_s': raw.get('urgent_hold_min_range_s'),
        'urgent_turn_cooldown_range_s': raw.get('urgent_turn_cooldown_range_s'),
        'vertical_px': float(raw.get('vertical_px', 85.0)),
    }


def _evaluate_facing(
    direction: str,
    mobs: list[dict],
    px: float,
    reach: float,
    platform,
    hazards: dict | None,
    attacks: dict,
    hurt: frozenset,
    opts: dict,
) -> tuple[float, str]:
    """模拟面朝 direction 放 1 发技能后各目标的综合风险分（越低越好）及主风险标签。"""
    sign = -1.0 if direction == 'left' else 1.0
    push_px = opts['push_px']
    cliff_danger = opts['cliff_danger_px']
    face_danger = opts['face_danger_px']
    push_out_limit = max(90.0, reach - opts['push_out_margin_px'])
    pull_start = opts['pull_start_px']

    left_cliff = bool(hazards and hazards.get('left') == 'cliff' and platform is not None
                      and (px - float(platform.x_min)) <= cliff_danger)
    right_cliff = bool(hazards and hazards.get('right') == 'cliff' and platform is not None
                       and (float(platform.x_max) - px) <= cliff_danger)

    risk = 0.0
    top_tag = ''
    top_score = 0.0

    def _add(delta: float, tag: str):
        nonlocal risk, top_tag, top_score
        risk += delta
        if delta > top_score:
            top_score = delta
            top_tag = tag

    for m in mobs:
        mx = float(m['world'][0])
        dx = mx - px
        next_mx = mx + sign * push_px
        if platform is not None:
            # 贴在平台左/右边界的怪无法再被往平台外推（实测 3300 处截断）
            lo_m = float(platform.x_min) + 10.0
            hi_m = float(platform.x_max) - 10.0
            if lo_m <= hi_m:
                next_mx = min(max(next_mx, lo_m), hi_m)
        next_dx = next_mx - px
        abs_dx = abs(dx)
        abs_next = abs(next_dx)
        moved_toward = abs_next < abs_dx - 2.0
        moved_away = abs_next > abs_dx + 2.0

        tid = m.get('track_id')
        hp = m.get('hp_ratio')
        is_long = is_long_range_mob(m.get('mob_id'), reach, attacks)
        is_multi = is_long or (tid in hurt) or (isinstance(hp, (int, float)) and 0.0 < float(hp) < 0.99)

        # 1. 悬崖防自杀吸怪：靠左悬崖时把右边的怪往左吸到自己脸上会直接被撞进岩浆
        if left_cliff and dx > 0 and moved_toward and abs_next < 120.0:
            _add(1500.0 if abs_next < 85.0 else 1000.0, 'cliff_protect')
        if right_cliff and dx < 0 and moved_toward and abs_next < 120.0:
            _add(1500.0 if abs_next < 85.0 else 1000.0, 'cliff_protect')

        # 2. 防把背后的怪吸进贴脸撞飞区（<78px）
        if moved_toward and abs_next < face_danger:
            _add(650.0 if abs_next < 58.0 else 400.0, 'avoid_suck_bump')

        # 3. 防把多血/长手远程怪推出技能框外
        # 短手怪若已濒死（血条 ≤30% 一击即死）不为其特意中断连发转身；单只短手怪分值低于 hold_threshold，只在起手或成群外推时调整
        if is_multi and moved_away:
            near_dead = (not is_long) and isinstance(hp, (int, float)) and float(hp) <= 0.30
            if not near_dead:
                if abs_next > reach:
                    _add(450.0 if is_long else 180.0, 'keep_ranged_in')
                elif abs_next > push_out_limit:
                    _add(260.0 if is_long else 80.0, 'keep_ranged_in')

        # 4. 把外缘远程怪拉进安全腹地奖励
        if is_long and abs_dx >= pull_start and moved_toward and abs_next >= face_danger:
            risk -= 40.0

    return risk, top_tag


def choose_push_facing(
    perception: dict,
    platform,
    hazards: dict | None,
    current_facing: str | None,
    cfg: dict,
    *,
    mob_attacks: dict | None = None,
    hurt: frozenset = frozenset(),
    holding: bool = False,
) -> FacingDecision | None:
    """为无朝向限制的对称技能决定是否需要转身。不需要转身返回 None。"""
    opts = push_facing_settings(cfg)
    if not opts['enabled'] or opts['push_px'] <= 0:
        return None
    skill = selected_skill(cfg)
    if skill.get('needs_facing'):
        return None
    pose = (perception or {}).get('pose') or {}
    px, py = pose.get('x'), pose.get('feet_y')
    if not (isinstance(px, (int, float)) and isinstance(py, (int, float))
            and math.isfinite(float(px)) and math.isfinite(float(py))):
        return None
    px, py = float(px), float(py)
    reach = float(horizontal_reach(skill))
    if reach <= 0:
        return None
    vy = opts['vertical_px']
    release_empty = bool(cfg.get('combat', {}).get('release_on_empty_bar', False))
    release_die_vanish = bool(cfg.get('combat', {}).get('release_on_die_vanish', True))
    candidates = [
        m for m in live_mobs(perception)
        if m.get('in_range')
        and not (release_empty and m.get('hp_empty'))
        and not (release_die_vanish and m.get('die_vanished'))
        and abs(float(m['world'][1]) - py) <= vy
        and abs(float(m['world'][0]) - px) <= reach + 25.0
    ]
    if not candidates:
        return None

    attacks = load_mob_attacks() if mob_attacks is None else mob_attacks
    left_risk, left_tag = _evaluate_facing('left', candidates, px, reach, platform, hazards, attacks, hurt, opts)
    right_risk, right_tag = _evaluate_facing('right', candidates, px, reach, platform, hazards, attacks, hurt, opts)

    if current_facing not in ('left', 'right'):
        best = 'left' if left_risk <= right_risk else 'right'
        other = 'right' if best == 'left' else 'left'
        best_r, other_r = (left_risk, right_risk) if best == 'left' else (right_risk, left_risk)
        gain = other_r - best_r
        if gain < opts['start_threshold']:
            return None
        tag = right_tag if best == 'left' else left_tag
        return FacingDecision(best, tag or 'pull_ranged_in', gain, other_r, best_r, urgent=(tag == 'cliff_protect'))

    other = 'right' if current_facing == 'left' else 'left'
    cur_r, cur_tag = (left_risk, left_tag) if current_facing == 'left' else (right_risk, right_tag)
    oth_r, _ = (right_risk, right_tag) if current_facing == 'left' else (left_risk, left_tag)
    gain = cur_r - oth_r
    threshold = opts['hold_threshold'] if holding else opts['start_threshold']
    if gain < threshold:
        return None
    return FacingDecision(
        direction=other,
        reason=cur_tag or 'pull_ranged_in',
        gain=gain,
        current_risk=cur_r,
        chosen_risk=oth_r,
        urgent=(cur_tag == 'cliff_protect'),
    )
