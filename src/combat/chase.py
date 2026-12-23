"""同平台追怪（docs/backlog/MOB_CHASE.md §4.1–§4.5）：纯函数选落点 + 追击会话的方向承诺与失败计数。

不按键、不读画面。可追 = 站在本平台允许区间内某处技能框能碰到它（按预测位置），不看它被映射到哪个平台。
怪的位置只按速度外推 0.5s 内、位移限幅 60px（11-03 两次采集：再远速度外推比「不动」还差）。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random

from src.combat.sites import is_long_range_mob, load_mob_attacks
from src.combat.targeting import coverage_at, live_mobs
from src.common.skills import hit_mode, hold_hysteresis_px, horizontal_reach, near_gap, selected_skill
from src.input.humanize import HoldSampler, bounded_point

_JITTER_RNG = random.Random()

DEFAULTS = {'max_chase_px': None, 'respawn_s': 7., 'stand_px': 80., 'min_walk_px': 60., 'hurt_min_walk_px': 28.,
            'goal_jitter_px': 0., 'edge_goal_jitter_px': 36., 'predict_s': .5, 'max_predict_px': 60.,
            'max_mob_speed': 180., 'min_track_age_s': .25, 'incoming_wait_s': 1., 'near_gap_px': 60.,
            'near_wait_s': 1., 'far_gap_px': 150., 'replan_px': 120.,
            'replan_after_s': 1., 'commit_s': 1.5, 'cooldown_s': 1., 'engage_hold_s': 1.,
            'arrive_grace_s': 1., 'max_failures': 3, 'unreachable_s': 60., 'idle_s': 1., 'edge_return_px': 30.,
            'wave_clear': True, 'wave_urgent_s': 2., 'hurt_s': 7., 'hurt_stay_px': 240.,
            'hurt_step_enabled': True, 'hurt_step_out_s': 0.7, 'hurt_step_max_gap_px': 150.0,
            'hurt_step_min_walk_px': 30.0, 'hurt_step_max_walk_px': 180.0, 'hurt_step_inset_px': 35.0,
            'hurt_step_stop_margin_px': 20.0, 'hurt_step_min_hold_s': 0.45,
            'hurt_step_cooldown_s': 2.8, 'hurt_step_avoid_px': 55.0,
            'ranged_chase_inset_px': 35.0, 'ranged_engage_inset_px': 35.0, 'ranged_step_enabled': True,
            'hurt_step_out_range_s': None, 'hurt_step_min_hold_range_s': None, 'hurt_step_cooldown_range_s': None,
            'near_wait_range_s': None, 'cooldown_range_s': None, 'engage_hold_range_s': None,
            'commit_range_s': None, 'replan_after_range_s': None, 'arrive_grace_range_s': None}


def chase_settings(cfg):
    return {**DEFAULTS, **(cfg.get('combat', {}).get('chase') or {})}


def max_chase_distance(cfg, round_trip):
    """最远追多远：一轮刷新（11-03 实测 7.0 秒）内走得到的距离；定点开要走回定点，按往返算减半。
    配置里写了 max_chase_px 就用配置值。"""
    opts = chase_settings(cfg)
    if opts.get('max_chase_px') is not None:
        return float(opts['max_chase_px'])
    reach = float(opts['respawn_s'])*float(cfg['physics']['walk_speed'])
    return reach/2 if round_trip else reach


@dataclass(frozen=True)
class ChaseTarget:
    track_id: int
    x: float          # 当前世界 x
    x_pred: float     # 到达时预测 x
    vx: float         # 采用的速度（不可信时为 0）


@dataclass(frozen=True)
class ChasePlan:
    goal_x: float
    hits: int
    walk_s: float
    targets: tuple
    gap_px: float = 0.      # 最近的目标离技能框边多远（按预测位置）；够远时不必站着等它自己走过来
    hurt: int = 0           # 落点能打到的残怪（挨过打还没死）数

    def brief(self, x):
        return {'goal_x': round(self.goal_x, 1), 'hits': self.hits, 'hurt': self.hurt, 'walk_s': round(self.walk_s, 2),
                'gap_px': round(self.gap_px, 1),
                'direction': 'right' if self.goal_x > x else 'left',
                'targets': [{'track_id': t.track_id, 'x': round(t.x, 1), 'x_pred': round(t.x_pred, 1),
                             'vx': round(t.vx, 1)} for t in self.targets]}


def _velocity(mob, now, opts):
    """速度只在轨迹够久、数值可信时使用，否则当作不动。"""
    v = mob.get('velocity')
    first = mob.get('first_seen')
    try:
        vx = float(v[0])
    except (TypeError, ValueError, IndexError):
        return 0.
    if not math.isfinite(vx) or abs(vx) > opts['max_mob_speed']:
        return 0.
    if first is None or now is None or now-float(first) < opts['min_track_age_s']:
        return 0.
    return vx


def mob_velocity(mob, now, cfg):
    """怪的横向速度（px/s），与追怪同一可信度规则：轨迹不够久或数值异常时当作不动。"""
    return _velocity(mob, now, chase_settings(cfg))


def plan_chase(perception, platform, bounds, cfg, *, now=None, home_x=None, unreachable=frozenset(),
               round_trip=False, near_ok=True, dead=frozenset(), hurt=frozenset(), mob_attacks=None):
    """返回 (ChasePlan | None, 原因)。bounds 为本平台允许站的区间（清怪端点）；原因用于 chase_skip。
    round_trip：定点开时追完要走回定点，最远距离按往返算。
    near_ok=False 时，目标离技能框边不到 near_gap_px 就先不追（原因 near）：多半一迈步就进框，走出来只是一小步。
    hurt：挨过打还没死的怪（残怪）。落点先比能打到几只残怪，再比总数——打不死一击时别丢下打了一半的怪去打新怪
    （11-25 实测 29 次场上有残怪的追怪里 16 次追了别的怪，残怪离人中位 92px）。"""
    opts = chase_settings(cfg)
    limit = max_chase_distance(cfg, round_trip)
    pose = (perception or {}).get('pose', {})
    x = pose.get('x')
    if platform is None or x is None or not math.isfinite(float(x)):
        return None, 'no_pose'
    mobs = [m for m in live_mobs(perception) if m['track_id'] not in dead]     # dead：见过死亡的轨迹
    if any(m.get('in_range') for m in mobs):
        return None, 'engaged'
    skill = selected_skill(cfg)
    reach = horizontal_reach(skill)
    mode = hit_mode(cfg)
    attacks = load_mob_attacks() if mob_attacks is None else mob_attacks
    speed = float(cfg['physics']['walk_speed'])
    lead = float(perception.get('age_s') or 0.) + float(cfg['motion'].get('input_latency_ms', 50))/1000.
    left, right = (float(v) for v in bounds)
    inset = float(cfg['combat'].get('attack_range_margin_px', 0))
    ranged_inset = max(inset, min(float(opts.get('ranged_chase_inset_px', 35.0)), max(0.0, reach - 40.0)))
    here_y = platform.surface_y_at(float(x))
    candidates, incoming = [], 0
    long_range_ids = set()
    for m in mobs:
        if m['track_id'] in unreachable or abs(m['world'][0]-x) > limit:
            continue
        is_hurt = m['track_id'] in hurt
        is_ranged = is_long_range_mob(m.get('mob_id'), reach, attacks)
        if is_ranged:
            long_range_ids.add(m['track_id'])
        # 冰咆哮命中的残怪处于冰冻定身状态，忽略冻结前残留的平滑速度，不外推位移也不当作会自己走进框的 incoming
        vx = 0. if is_hurt else _velocity(m, now, opts)
        mx = float(m['world'][0])
        gap = abs(mx-x)-reach
        # 手比当前技能长的远程/长手怪（如火焰猎犬 300px > 冰咆哮 200px）会停在框外开炮，不当作会自己走进框的 incoming
        if not is_hurt and not is_ranged and vx and (mx-x)*vx < 0 and abs(vx) > 20 and gap/abs(vx) <= opts['incoming_wait_s']:
            # 正朝人走来、很快自己进框：等它。只算站在原地打得到高度的怪（上层平台路过的不算）
            box = m.get('world_bbox')
            level = dict(
                m,
                world=(float(x), float(m['world'][1])),
                world_bbox=None if not box else (box[0]+float(x)-mx, box[1], box[2], box[3]),
            )
            if coverage_at([level], float(x), here_y, skill, 0., mode=mode):
                incoming += 1
            continue
        dx = max(-opts['max_predict_px'], min(opts['max_predict_px'], vx*min(opts['predict_s'], lead+abs(gap)/speed)))
        candidates.append((m, mx, dx, vx))
    if incoming and not any(m['track_id'] in hurt or m['track_id'] in long_range_ids for m, _, _, _ in candidates):
        # 有怪马上自己进框时不去追别的满血近战怪；但场上有残怪或长手远程怪时优先贴近冻住
        return None, 'incoming'
    if not candidates:
        return None, 'no_target'
    shifted = []
    for m, mx, dx, vx in candidates:
        box = m.get('world_bbox')
        moved = dict(
            m,
            world=(mx+dx, float(m['world'][1])),
            world_bbox=None if not box else (box[0]+dx, box[1], box[2], box[3]),
        )
        shifted.append(moved)
    # 落点放在离怪 stand_px 处（比技能半宽近）：一次走够，怪一进框就由「进框即停」停下，
    # 不会因为落点刚好卡在框边、怪一动就再派一段短行走（11-03 实测小碎步：一段 p50 只走 0.44s）。
    # 贴身打不到的技能（双飞斩身前 65px 才开始找怪）：落点至少离怪 近端空档 + 最短一步，
    # 怪在空档里时总能走开一步拉出距离，不会因为「太短的一步不走」卡在原地打不到。
    stand = min(max(opts['stand_px'], near_gap(skill)+opts['min_walk_px']), max(0., reach-20.))
    positions = set()
    for m, mx, dx, vx in candidates:
        for side in (-1, 1):
            positions.add(round(min(max(mx+dx+side*stand, left), right), 1))
    home = float(x if home_x is None else home_x)
    best = None
    ranged_shifted = [s for s in shifted if s['track_id'] in long_range_ids]
    for cx in positions:
        y = platform.surface_y_at(cx)
        hits = coverage_at(shifted, cx, y, skill, inset, mode=mode)
        if not hits:
            continue
        hurt_hits = coverage_at([s for s in shifted if s['track_id'] in hurt], cx, y, skill, inset, mode=mode) if hurt else 0
        # 追长手远程怪时优先选能把它扣进技能腹地（ranged_inset）的落点，防刚挂边又被推脱框反手喷火
        ranged_deep = coverage_at(ranged_shifted, cx, y, skill, ranged_inset, mode=mode) if ranged_shifted else 0
        key = (-hurt_hits, -ranged_deep, -hits, abs(cx-x)/speed, abs(cx-home))
        if best is None or key < best[0]:
            best = (key, cx, hits, hurt_hits, ranged_deep)
    if best is None:
        return None, 'no_cover'
    _, goal, hits, hurt_hits, ranged_deep = best
    # 冰咆哮残怪或长手远程怪缩短最短迈步门槛，避免卡在射程边缘白挨喷
    has_ranged_hit = ranged_deep > 0 or bool(ranged_shifted and coverage_at(ranged_shifted, goal, platform.surface_y_at(goal), skill, inset, mode=mode))
    min_walk = float(opts.get('hurt_min_walk_px', opts['min_walk_px'])) if (hurt_hits > 0 or has_ranged_hit) else float(opts['min_walk_px'])
    jitter = float(opts.get('goal_jitter_px') or 0.)
    if jitter > 0 and right > left:
        # 12-18 落点贴近平台边界时，先把抖动中心往内侧收进安全可行区间再自然撒点，消除 3.5px 贴墙扎堆
        hurt_shifted = [s for s in shifted if s['track_id'] in hurt] if hurt_hits else ()

        def _valid_goal(pt: float, *, boundary_relax: bool = False) -> bool:
            if abs(pt - x) < min_walk:
                return False
            cy = platform.surface_y_at(pt)
            cov_inset = 0.0 if (boundary_relax and mode == 'foot') else inset
            if cy is None or coverage_at(shifted, pt, cy, skill, cov_inset, mode=mode) < hits:
                return False
            if hurt_hits and coverage_at(hurt_shifted, pt, cy, skill, cov_inset, mode=mode) < hurt_hits:
                return False
            if ranged_deep and not boundary_relax and coverage_at(ranged_shifted, pt, cy, skill, ranged_inset, mode=mode) < ranged_deep:
                return False
            return True

        edge_span = max(jitter, float(opts.get('edge_goal_jitter_px') or 0.))
        near_right = (right - goal) < jitter
        near_left = (goal - left) < jitter
        lo_j, hi_j = max(left, goal - jitter), min(right, goal + jitter)
        center, sigma_ratio = goal, 0.50
        relax = False
        if near_right and not near_left:
            # 沿右墙向平台内侧探寻保持同等命中的最远安全点，把中心内收避免半高斯死贴右边界
            relax = True
            inward = goal
            probe_lo = max(left, right - edge_span)
            for frac in (1.0, 0.8, 0.6, 0.45, 0.3, 0.15):
                pt = round(right - (right - probe_lo) * frac, 1)
                if pt < goal and _valid_goal(pt, boundary_relax=True):
                    inward = pt
                    break
            if inward < right - 1.0:
                lo_j, hi_j = inward, right
                center = inward + (right - inward) * 0.48
                sigma_ratio = 0.55
        elif near_left and not near_right:
            relax = True
            inward = goal
            probe_hi = min(right, left + edge_span)
            for frac in (1.0, 0.8, 0.6, 0.45, 0.3, 0.15):
                pt = round(left + (probe_hi - left) * frac, 1)
                if pt > goal and _valid_goal(pt, boundary_relax=True):
                    inward = pt
                    break
            if inward > left + 1.0:
                lo_j, hi_j = left, inward
                center = left + (inward - left) * 0.52
                sigma_ratio = 0.55
        for _ in range(8):
            cand = round(bounded_point(center, lo_j, hi_j, rng=_JITTER_RNG, sigma_ratio=sigma_ratio), 1)
            if _valid_goal(cand, boundary_relax=relax):
                goal = cand
                break
    if abs(goal-x) < min_walk:
        return None, 'close'                 # 太短的一步不走：等怪自己过来或下次一起走
    targets = tuple(ChaseTarget(m['track_id'], mx, mx+dx, vx) for m, mx, dx, vx in candidates
                    if coverage_at([s for s in shifted if s['track_id'] == m['track_id']], goal,
                                   platform.surface_y_at(goal), skill, inset, mode=mode))
    gap = min(abs(t.x_pred-x) for t in targets)-reach if targets else 0.
    # 冰冻残怪或手比我长的远程怪不会自己走进框，不压 near 等待
    if not near_ok and not hurt_hits and not has_ranged_hit and targets and gap < opts['near_gap_px']:
        return None, 'near'
    return ChasePlan(goal, hits, abs(goal-x)/speed, targets, gap, hurt_hits), 'ok'


def plan_hurt_step_in(perception, platform, bounds, cfg, *, now=None, dead=frozenset(),
                      hurt=frozenset(), hurt_out_since=None, hurt_out_need=None, unreachable=frozenset(),
                      ranged_threats=frozenset()) -> ChasePlan | None:
    """框内仍有别的怪时，若框外不远有同层残怪或正瞄着我开炮的长手远程怪，给出将其圈进攻击框的短距靠步方案。"""
    opts = chase_settings(cfg)
    priority_ids = set(hurt or ()) | (set(ranged_threats or ()) if opts.get('ranged_step_enabled', True) else set())
    if not opts.get('hurt_step_enabled', True) or platform is None or not priority_ids or not bounds or len(bounds) != 2:
        return None
    pose = (perception or {}).get('pose', {})
    raw_x = pose.get('x')
    if raw_x is None or not math.isfinite(float(raw_x)):
        return None
    px = float(raw_x)
    left, right = float(bounds[0]), float(bounds[1])
    if right < left:
        return None
    skill = selected_skill(cfg)
    reach = float(horizontal_reach(skill))
    mode = hit_mode(cfg)
    if not math.isfinite(reach) or reach <= 0.:
        return None
    speed = float(cfg['physics']['walk_speed'])
    here_y = platform.surface_y_at(px)
    mobs = [m for m in live_mobs(perception) if m['track_id'] not in dead]
    max_gap = float(opts['hurt_step_max_gap_px'])
    out_s = float(opts['hurt_step_out_s'])

    out_hurt = []
    for m in mobs:
        tid = m['track_id']
        if tid not in priority_ids or tid in unreachable or m.get('in_range'):
            continue
        mx, my = float(m['world'][0]), float(m['world'][1])
        if abs(my - here_y) > 55.0 or abs(mx - px) - reach > max_gap:
            continue
        need_out = float(hurt_out_need.get(tid, out_s)) if hurt_out_need is not None else out_s
        if hurt_out_since is not None and now is not None and (float(now) - float(hurt_out_since.get(tid, now))) < need_out:
            continue
        out_hurt.append(m)
    if not out_hurt:
        return None

    inset = min(float(opts['hurt_step_inset_px']), max(0.0, reach - 40.0))
    min_walk = float(opts['hurt_step_min_walk_px'])
    max_walk = float(opts['hurt_step_max_walk_px'])
    stand = min(max(float(opts['stand_px']), near_gap(skill) + float(opts['min_walk_px'])), max(0.0, reach - 20.0))
    offsets = (max(0.0, reach - inset), max(stand, reach - inset - 35.0), stand)
    positions = set()
    for m in out_hurt:
        mx = float(m['world'][0])
        side = -1.0 if mx > px else 1.0
        for off in offsets:
            cx = round(min(max(mx + side * off, left), right), 1)
            if min_walk <= abs(cx - px) <= max_walk:
                positions.add(cx)
    if not positions:
        return None

    all_hurt_mobs = [m for m in mobs if m['track_id'] in priority_ids]
    avoid_px = float(opts['hurt_step_avoid_px'])
    hyst = hold_hysteresis_px(cfg) if mode == 'foot' else 0.0
    best = None
    for cx in sorted(positions):
        cy = platform.surface_y_at(cx)
        out_hits = coverage_at(out_hurt, cx, cy, skill, inset, mode=mode)
        if out_hits <= 0:
            continue
        all_hurt_hits = coverage_at(all_hurt_mobs, cx, cy, skill, 0.0, mode=mode, hold_hysteresis_px=hyst)
        total_hits = coverage_at(mobs, cx, cy, skill, 0.0, mode=mode, hold_hysteresis_px=hyst)
        crowd_danger = sum(
            1 for m in mobs
            if abs(float(m['world'][1]) - cy) <= 55.0 and abs(float(m['world'][0]) - cx) < avoid_px
        )
        key = (-out_hits, crowd_danger, -all_hurt_hits, -total_hits, abs(cx - px))
        if best is None or key < best[0]:
            best = (key, cx, cy, out_hits, total_hits)
    if best is None:
        return None
    best_key, goal_x, goal_y, out_hits, total_hits = best
    best_crowd, best_all_hurt = best_key[1], -best_key[2]
    jitter = float(opts.get('goal_jitter_px') or 0.)
    if jitter > 0 and right > left:
        lo_j, hi_j = max(left, goal_x - jitter), min(right, goal_x + jitter)
        for _ in range(6):
            cand = round(bounded_point(goal_x, lo_j, hi_j, rng=_JITTER_RNG), 1)
            if not (min_walk <= abs(cand - px) <= max_walk):
                continue
            cy = platform.surface_y_at(cand)
            if any(abs(cand - float(m['world'][0])) > max(0.0, reach - inset) for m in out_hurt):
                continue
            if coverage_at(out_hurt, cand, cy, skill, inset, mode=mode) < out_hits:
                continue
            if coverage_at(all_hurt_mobs, cand, cy, skill, 0.0, mode=mode, hold_hysteresis_px=hyst) < best_all_hurt:
                continue
            if coverage_at(mobs, cand, cy, skill, 0.0, mode=mode, hold_hysteresis_px=hyst) < total_hits:
                continue
            cand_danger = sum(
                1 for m in mobs
                if abs(float(m['world'][1]) - cy) <= 55.0 and abs(float(m['world'][0]) - cand) < avoid_px
            )
            if cand_danger > best_crowd:
                continue
            goal_x, goal_y = cand, cy
            break
    targets = tuple(
        ChaseTarget(m['track_id'], float(m['world'][0]), float(m['world'][0]), 0.0)
        for m in out_hurt if coverage_at([m], goal_x, goal_y, skill, inset, mode=mode)
    )
    if not targets:
        return None
    gap = min(abs(t.x - px) for t in targets) - reach
    return ChasePlan(goal_x, total_hits, abs(goal_x - px) / speed, targets, gap, out_hits)


class ChaseSession:
    """一次次追击之间的约束：方向承诺、两次追击的最小间隔、到点后仍打不到的失败计数。"""

    def __init__(self, cfg):
        self.opts = chase_settings(cfg)
        self.direction = 0
        self.committed_until = self.cooldown_until = 0.
        self.arrived_at = None
        self._arrive_grace_cur = None
        self.targets = ()
        self.failures = {}
        self.unreachable_until = {}
        self.near_since = None
        self._near_need = None
        ranges = {}
        for key, name in (('near_wait_range_s', 'near_wait'), ('cooldown_range_s', 'cooldown'),
                          ('commit_range_s', 'commit'), ('arrive_grace_range_s', 'arrive_grace')):
            raw = self.opts.get(key)
            if isinstance(raw, (list, tuple)) and len(raw) == 3 and float(raw[2]) > float(raw[0]):
                ranges[name] = tuple(float(v) * 1000.0 for v in raw)
        self._sampler = HoldSampler(ranges, 0.5, _JITTER_RNG) if ranges else None

    def _sample(self, name: str, fallback_key: str) -> float:
        default_s = float(self.opts[fallback_key])
        if self._sampler is not None and name in self._sampler.ranges:
            return self._sampler.seconds(name, default_s)
        return default_s

    def near_allowed(self, now):
        """离框边很近的怪等满 near_wait_s 还没自己进框，才走过去（11-03 实测 28% 的追怪行走不到 40px）。"""
        if self.near_since is None:
            return False
        if self._sampler is not None and 'near_wait' in self._sampler.ranges:
            if self._near_need is None or self._near_need[0] != self.near_since:
                self._near_need = (self.near_since, self._sampler.seconds('near_wait', float(self.opts['near_wait_s'])))
            need = self._near_need[1]
        else:
            need = float(self.opts['near_wait_s'])
        return now - self.near_since >= need

    def note(self, reason, now):
        if reason == 'near':
            self.near_since = now if self.near_since is None else self.near_since
        elif reason != 'ok' or self.near_allowed(now):
            self.near_since = None
            self._near_need = None

    def unreachable(self, now):
        for tid, until in list(self.unreachable_until.items()):
            if now >= until:
                del self.unreachable_until[tid]
                self.failures.pop(tid, None)
        return frozenset(self.unreachable_until)

    def far(self, plan):
        """目标离技能框边超过 far_gap_px：不会自己走进来，站着等只是白等。
        11-10 实测：追击里「站着、框里没怪、同层有可追的怪」占 12% 的时间，一轮 7 秒里最后一只怪 p90 在第 6.5 秒才打掉。"""
        return plan is not None and getattr(plan, 'gap_px', 0.) >= self.opts['far_gap_px']

    def allows(self, plan, x, now, urgent=False):
        """方向承诺期内只接受同方向的新落点；两次追击之间至少隔 cooldown_s（目标够远或正在补冰冻残怪时不隔）。
        urgent（快到刷新、清残怪）时两条都不管：残怪活过刷新时刻，它的刷新点这一轮就不补怪。"""
        if urgent:
            return True
        direction = 1 if plan.goal_x > x else -1
        has_hurt = getattr(plan, 'hurt', 0) > 0
        if now < self.cooldown_until and not self.far(plan) and not has_hurt:
            return False
        if has_hurt:
            return True
        return not (self.direction and direction != self.direction and now < self.committed_until)

    def start(self, plan, x, now):
        direction = 1 if plan.goal_x > x else -1
        if direction != self.direction or now >= self.committed_until:
            self.committed_until = now + self._sample('commit', 'commit_s')
        self.direction = direction
        self.targets = tuple(t.track_id for t in plan.targets)
        self.arrived_at = None
        self._arrive_grace_cur = None

    def arrived(self, now):
        self.arrived_at = now
        self._arrive_grace_cur = self._sample('arrive_grace', 'arrive_grace_s')

    def engaged(self, now):
        """目标进了技能框：本次追击成功，清掉这些目标的失败计数。"""
        for tid in self.targets:
            self.failures.pop(tid, None)
        self.arrived_at = None
        self._arrive_grace_cur = None

    def check_arrival(self, now):
        """到点后 arrive_grace_s 仍没打到：记失败；返回是否该放弃这次追击。"""
        grace = float(self.opts['arrive_grace_s']) if self._arrive_grace_cur is None else self._arrive_grace_cur
        if self.arrived_at is None or now - self.arrived_at < grace:
            return False
        for tid in self.targets:
            count = self.failures.get(tid, 0)+1
            self.failures[tid] = count
            if count >= self.opts['max_failures']:
                self.unreachable_until[tid] = now+self.opts['unreachable_s']
        self.arrived_at = None
        self._arrive_grace_cur = None
        return True

    def finish(self, now):
        self.cooldown_until = now + self._sample('cooldown', 'cooldown_s')
        self.arrived_at = None
        self._arrive_grace_cur = None
