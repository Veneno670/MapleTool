"""同平台追怪（docs/backlog/MOB_CHASE.md §4.1–§4.5）：纯函数选落点 + 追击会话的方向承诺与失败计数。

不按键、不读画面。可追 = 站在本平台允许区间内某处技能框能碰到它（按预测位置），不看它被映射到哪个平台。
怪的位置只按速度外推 0.5s 内、位移限幅 60px（11-03 两次采集：再远速度外推比「不动」还差）。
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from src.combat.targeting import coverage_at, live_mobs
from src.common.skills import horizontal_reach, near_gap, selected_skill

DEFAULTS = {'max_chase_px': None, 'respawn_s': 7., 'stand_px': 80., 'min_walk_px': 60., 'predict_s': .5, 'max_predict_px': 60.,
            'max_mob_speed': 180., 'min_track_age_s': .25, 'incoming_wait_s': 1., 'near_gap_px': 60.,
            'near_wait_s': 1., 'far_gap_px': 150., 'replan_px': 120.,
            'replan_after_s': 1., 'commit_s': 1.5, 'cooldown_s': 1., 'engage_hold_s': 1.,
            'arrive_grace_s': 1., 'max_failures': 3, 'unreachable_s': 60., 'idle_s': 1., 'edge_return_px': 30.,
            'wave_clear': True, 'wave_urgent_s': 2., 'hurt_s': 4., 'hurt_stay_px': 200.}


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
               round_trip=False, near_ok=True, dead=frozenset(), hurt=frozenset()):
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
    speed = float(cfg['physics']['walk_speed'])
    lead = float(perception.get('age_s') or 0.) + float(cfg['motion'].get('input_latency_ms', 50))/1000.
    left, right = (float(v) for v in bounds)
    inset = float(cfg['combat'].get('attack_range_margin_px', 0))
    here_y = platform.surface_y_at(float(x))
    candidates, incoming = [], 0
    for m in mobs:
        if m['track_id'] in unreachable or abs(m['world'][0]-x) > limit:
            continue
        vx = _velocity(m, now, opts)
        mx = float(m['world'][0])
        gap = abs(mx-x)-reach
        if vx and (mx-x)*vx < 0 and abs(vx) > 20 and gap/abs(vx) <= opts['incoming_wait_s']:
            # 正朝人走来、很快自己进框：等它。只算站在原地打得到高度的怪（上层平台路过的不算）
            box = m.get('world_bbox')
            level = dict(m, world_bbox=None if not box else (box[0]+float(x)-mx, box[1], box[2], box[3]))
            if coverage_at([level], float(x), here_y, skill, 0.):
                incoming += 1
            continue
        dx = max(-opts['max_predict_px'], min(opts['max_predict_px'], vx*min(opts['predict_s'], lead+abs(gap)/speed)))
        candidates.append((m, mx, dx, vx))
    if incoming:
        # 有怪马上自己进框时不去追别的怪：11-04 实测 47 次不到 40px 的追怪行走里 17 次是这样——
        # 刚朝远处的怪迈步，近处这只就进了框，停下打它，往往接着反向（左右来回）
        return None, 'incoming'
    if not candidates:
        return None, 'no_target'
    shifted = []
    for m, mx, dx, vx in candidates:
        box = m.get('world_bbox')
        moved = dict(m, world_bbox=None if not box else (box[0]+dx, box[1], box[2], box[3]))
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
    for cx in positions:
        y = platform.surface_y_at(cx)
        hits = coverage_at(shifted, cx, y, skill, inset)
        if not hits:
            continue
        hurt_hits = coverage_at([s for s in shifted if s['track_id'] in hurt], cx, y, skill, inset) if hurt else 0
        key = (-hurt_hits, -hits, abs(cx-x)/speed, abs(cx-home))
        if best is None or key < best[0]:
            best = (key, cx, hits, hurt_hits)
    if best is None:
        return None, 'no_cover'
    _, goal, hits, hurt_hits = best
    if abs(goal-x) < opts['min_walk_px']:
        return None, 'close'                 # 太短的一步不走：等怪自己过来或下次一起走
    targets = tuple(ChaseTarget(m['track_id'], mx, mx+dx, vx) for m, mx, dx, vx in candidates
                    if coverage_at([s for s in shifted if s['track_id'] == m['track_id']], goal,
                                   platform.surface_y_at(goal), skill, inset))
    gap = min(abs(t.x_pred-x) for t in targets)-reach if targets else 0.
    if not near_ok and targets and gap < opts['near_gap_px']:
        return None, 'near'
    return ChasePlan(goal, hits, abs(goal-x)/speed, targets, gap, hurt_hits), 'ok'


class ChaseSession:
    """一次次追击之间的约束：方向承诺、两次追击的最小间隔、到点后仍打不到的失败计数。"""

    def __init__(self, cfg):
        self.opts = chase_settings(cfg)
        self.direction = 0
        self.committed_until = self.cooldown_until = 0.
        self.arrived_at = None
        self.targets = ()
        self.failures = {}
        self.unreachable_until = {}
        self.near_since = None

    def near_allowed(self, now):
        """离框边很近的怪等满 near_wait_s 还没自己进框，才走过去（11-03 实测 28% 的追怪行走不到 40px）。"""
        return self.near_since is not None and now-self.near_since >= self.opts['near_wait_s']

    def note(self, reason, now):
        if reason == 'near':
            self.near_since = now if self.near_since is None else self.near_since
        elif reason != 'ok' or self.near_allowed(now):
            self.near_since = None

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
        """方向承诺期内只接受同方向的新落点；两次追击之间至少隔 cooldown_s（目标够远时不隔，见 far）。
        urgent（快到刷新、清残怪）时两条都不管：残怪活过刷新时刻，它的刷新点这一轮就不补怪。"""
        if urgent:
            return True
        direction = 1 if plan.goal_x > x else -1
        if now < self.cooldown_until and not self.far(plan):
            return False
        return not (self.direction and direction != self.direction and now < self.committed_until)

    def start(self, plan, x, now):
        direction = 1 if plan.goal_x > x else -1
        if direction != self.direction or now >= self.committed_until:
            self.committed_until = now+self.opts['commit_s']
        self.direction = direction
        self.targets = tuple(t.track_id for t in plan.targets)
        self.arrived_at = None

    def arrived(self, now):
        self.arrived_at = now

    def engaged(self, now):
        """目标进了技能框：本次追击成功，清掉这些目标的失败计数。"""
        for tid in self.targets:
            self.failures.pop(tid, None)
        self.arrived_at = None

    def check_arrival(self, now):
        """到点后 arrive_grace_s 仍没打到：记失败；返回是否该放弃这次追击。"""
        if self.arrived_at is None or now-self.arrived_at < self.opts['arrive_grace_s']:
            return False
        for tid in self.targets:
            count = self.failures.get(tid, 0)+1
            self.failures[tid] = count
            if count >= self.opts['max_failures']:
                self.unreachable_until[tid] = now+self.opts['unreachable_s']
        self.arrived_at = None
        return True

    def finish(self, now):
        self.cooldown_until = now+self.opts['cooldown_s']
        self.arrived_at = None
