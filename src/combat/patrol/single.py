"""合并后的「单平台」模式（docs/backlog/MOB_CHASE.md §4.0）：纯状态机，不按键、不读画面，只决定下一步。

始终守站点（hold / recenter，MOB_CHASE §4.11）；看到打不到的怪就追（chase，开关），吃花到时去吃花位等
（flower，开关；吃花位与站点分开，用户 11-04），吃到后回站点。patrol 状态只给没有站点的旧计划用。

update() 返回给战斗循环的指令：None、'cancel'（取消当前行走）、('walk', x, owner)（派发同平台行走，owner 为
'anchor_chase'、'flower' 或 'blind_step'）。掉落回归由战斗循环负责；这里只把「不在平台上」视为暂停追击。
"""
from __future__ import annotations

import math
import random

from src.combat.chase import ChaseSession, chase_settings
from src.input.humanize import HoldSampler, bounded_point

STATES = ('hold', 'recenter', 'patrol', 'chase', 'flower')
CHASE_OWNER, FLOWER_OWNER, BLIND_OWNER = 'anchor_chase', 'flower', 'blind_step'


class SinglePlatformPatrol:
    def __init__(self, plan, cfg, now):
        self.plan = plan
        self.anchor_on = plan.point is not None and plan.anchor
        self.opts = chase_settings(cfg)
        self.idle_s = float(cfg['patrol_route'].get('anchor', {}).get('idle_s', self.opts['idle_s']))
        # 回站点触发线（11-09 用户）：离站点超过这么远才走回去，走回去仍按站位容差算到站；
        # 两者分开，被撞开五六十 px 就原地接着打，不来回小步调整（±50px 容差时回站点短行走占 31%）
        self.return_px = max(float(plan.tolerance_px or 0.),
                             float(cfg['patrol_route'].get('anchor', {}).get('return_trigger_px', 80.)))
        stand_clear = getattr(plan, 'stand_clear_px', None)
        if stand_clear is not None:
            # 11-18：自动站点挪开了刷新点，被撞到刷新点旁边也要走回来，否则一直站在刷新点上
            self.return_px = max(float(plan.tolerance_px or 0.), min(self.return_px, float(stand_clear)))
        # 吃花位的等待半径（11-18 用户）：到过吃花位以后，被撞开这么远以内仍算在吃花位、原地接着打；
        # 神圣祈祷范围是祭司左右各 300px，长测里被撞开 100px 以内占 77%，离估算的范围边缘还留约 20px
        flower_cfg = {**(cfg['patrol_route'].get('flower') or {}), **(getattr(plan, 'flower', None) or {})}
        self.flower_stay_px = float(flower_cfg.get('stay_px') or 100.)
        self.flower_arrived = False     # 本次吃花已经到过吃花位（之后是「在点上等」，不再是「去的路上」）
        # 追完怪按刷新节拍决定回不回站点（11-18）
        anchor_cfg = cfg['patrol_route'].get('anchor', {})
        self.wave_wait = bool(anchor_cfg.get('wave_wait', True))
        self.wave_settle_s = float(anchor_cfg.get('wave_settle_s', .8))
        self.wave_walk_margin_s = float(anchor_cfg.get('wave_walk_margin_s', .5))
        self._rng = random.Random()
        idle_range_cfg = anchor_cfg.get('idle_range_s')
        self._idle_sampler = (
            HoldSampler({'idle': tuple(float(v) * 1000.0 for v in idle_range_cfg)}, 0.5, self._rng)
            if isinstance(idle_range_cfg, (list, tuple)) and len(idle_range_cfg) == 3
            and float(idle_range_cfg[2]) > float(idle_range_cfg[0]) else None
        )
        self._idle_caches: dict[str, tuple[float, float]] = {}
        eh_cfg = self.opts.get('engage_hold_range_s')
        self._engage_hold_sampler = (
            HoldSampler({'engage': tuple(float(v) * 1000.0 for v in eh_cfg)}, 0.5, self._rng)
            if isinstance(eh_cfg, (list, tuple)) and len(eh_cfg) == 3
            and float(eh_cfg[2]) > float(eh_cfg[0]) else None
        )
        ra_cfg = self.opts.get('replan_after_range_s')
        self._replan_after_sampler = (
            HoldSampler({'replan_after': tuple(float(v) * 1000.0 for v in ra_cfg)}, 0.5, self._rng)
            if isinstance(ra_cfg, (list, tuple)) and len(ra_cfg) == 3
            and float(ra_cfg[2]) > float(ra_cfg[0]) else None
        )
        ws_cfg = anchor_cfg.get('wave_settle_range_s')
        self._wave_settle_sampler = (
            HoldSampler({'wave_settle': tuple(float(v) * 1000.0 for v in ws_cfg)}, 0.5, self._rng)
            if isinstance(ws_cfg, (list, tuple)) and len(ws_cfg) == 3
            and float(ws_cfg[2]) > float(ws_cfg[0]) else None
        )
        self.recenter_jitter_px = float(anchor_cfg.get('recenter_jitter_px', 0.) or 0.)
        self._recenter_x = plan.point.x if plan.point is not None else None
        self.flower_jitter_px = float(flower_cfg.get('jitter_px', 0.) or 0.)
        self._flower_goal_x = self.flower_point.x if self.flower_point is not None else None
        linger_cfg = flower_cfg.get('linger_s')
        self._flower_linger = (HoldSampler({'linger': tuple(float(v) * 1000.0 for v in linger_cfg)}, 0.5, self._rng)
                               if isinstance(linger_cfg, (list, tuple)) and len(linger_cfg) == 3 else None)
        self.walk_speed = float(cfg.get('physics', {}).get('walk_speed') or 130.)
        self.recenter_after = 0.
        self.session = ChaseSession(cfg)
        from src.combat.waves import WaveClock
        self.waves = WaveClock(self.opts['respawn_s'])     # 清残怪：快到刷新时放宽追怪的各种等待（11-09）
        self.urgent_chases = 0
        self.state, self.since = ('recenter' if self.anchor_on else 'patrol'), now
        self.last_engaged = None
        self.chase_goal = None
        self.chase_walking = False
        self.chase_started = None
        self.engaged_in_chase = False   # 本次追击是否已经打到过（进过框）
        self.walk_started = None
        self._replan_after_cur = float(self.opts['replan_after_s'])
        self.hold_until = 0.
        self._engage_hold_cur: float | None = None
        self.blind_until = 0.           # 盲区退步后这段时间内站着打，不当作被撞开立刻回站点
        self.blind_hold_s = float(cfg.get('combat', {}).get('blind_zone', {}).get('hold_s', 2.))
        self.blind_steps = 0
        self.replan = None
        self.recenters = self.chases = self.chase_engaged = self.chase_failed = 0
        self.hold_s = 0.
        self.kills = dict.fromkeys(STATES, 0)
        self._last_update = now
        self.events = []

    # ---- 兼容定点模式的属性（脱困、走不动等逻辑沿用） ----

    @property
    def anchor_x(self):
        return self.plan.point.x if self.plan.point is not None else None

    @property
    def recenter_x(self):
        return self.anchor_x if self._recenter_x is None else self._recenter_x

    def _sample_recenter_x(self):
        ax = self.anchor_x
        if ax is None or self.recenter_jitter_px <= 0:
            self._recenter_x = ax
            return
        tol = float(self.plan.tolerance_px or 0.)
        span = min(self.recenter_jitter_px, tol * 0.7) if tol > 0 else self.recenter_jitter_px
        if span <= 1.0:
            self._recenter_x = ax
            return
        lo, hi = ax - span, ax + span
        bounds = getattr(self.plan, 'chase_bounds', None)
        if bounds is not None:
            lo, hi = max(lo, float(bounds[0])), min(hi, float(bounds[1]))
        self._recenter_x = round(bounded_point(ax, lo, hi, rng=self._rng), 1) if lo <= hi else ax

    def _idle_elapsed(self, now: float, anchor_ts: float | None, tag: str) -> bool:
        if anchor_ts is None:
            return True
        if self._idle_sampler is None:
            return now - anchor_ts >= self.idle_s
        cached = self._idle_caches.get(tag)
        if cached is None or cached[0] != anchor_ts:
            cached = (anchor_ts, self._idle_sampler.seconds('idle', self.idle_s))
            self._idle_caches[tag] = cached
        return now - anchor_ts >= cached[1]

    def _sample_flower_x(self):
        fp = self.flower_point
        fx = fp.x if fp is not None else None
        if fx is None or self.flower_jitter_px <= 0:
            self._flower_goal_x = fx
            return
        tol = float(self.plan.flower_tolerance_px or 0.)
        span = min(self.flower_jitter_px, tol * 0.65) if tol > 0 else self.flower_jitter_px
        if span <= 1.0:
            self._flower_goal_x = fx
            return
        lo, hi = fx - span, fx + span
        bounds = getattr(self.plan, 'chase_bounds', None)
        if bounds is not None:
            lo, hi = max(lo, float(bounds[0])), min(hi, float(bounds[1]))
        self._flower_goal_x = round(bounded_point(fx, lo, hi, rng=self._rng), 1) if lo <= hi else fx

    @property
    def flower_goal_x(self):
        return self.flower_point.x if self._flower_goal_x is None else self._flower_goal_x

    @property
    def moves(self):
        """是否允许扫荡按路线点派发移动：回定点、巡逻时允许；追击、吃花的行走由 update 直接给出。"""
        return self.state in ('recenter', 'patrol')

    @property
    def home_state(self):
        return 'recenter' if self.anchor_on else 'patrol'

    def _enter(self, state, now, reason):
        if state == self.state:
            return
        previous, self.state, self.since = self.state, state, now
        if state == 'flower':
            self.flower_arrived = False
            self._sample_flower_x()
        if state == 'recenter':
            self.recenters += 1
            self._sample_recenter_x()
        elif state == 'chase':
            self.chases += 1
        self.events.append({'timestamp': now, 'kind': 'anchor_state', 'from': previous, 'to': state,
                            'reason': reason, 'anchor': self.anchor_on})

    def note_kill(self):
        self.kills[self.state] += 1

    def begin_return(self, now):
        """意外掉落：放弃追击 / 吃花行走，回归后按 home_state 继续。"""
        self._leave_chase(now, 'off_platform', record=self.state == 'chase')
        self._enter(self.home_state, now, 'off_platform')

    def finish_return(self, now):
        self.last_engaged = None
        self._last_update = now
        self._enter('hold' if self.anchor_on else 'patrol', now, 'returned')

    def at_point(self, x, tolerance=None):
        point = self.plan.point
        if point is None or x is None:
            return False
        return abs(x-point.x) <= (self.plan.tolerance_px if tolerance is None else tolerance)

    def pushed_out(self, x):
        """被撞出追怪范围超过边距（那一侧没有合并小台阶，掉下去就是真跌落）。
        高成本悬崖侧收紧为 cliff_edge_return_px（默认 15px，使回撤触发线距悬崖 100px > 实测最大单次击飞 89px）。
        """
        if x is None or not math.isfinite(x):
            return False
        left, right = getattr(self.plan, 'effective_chase_bounds', self.plan.chase_bounds)
        merged = {s.side for s in getattr(self.plan, 'merged_steps', ())}
        hazards = getattr(self.plan, 'hazards', None) or {}
        margin = float(self.opts['edge_return_px'])
        cliff_margin = min(margin, float(self.opts.get('cliff_edge_return_px', 15.0)))
        l_margin = cliff_margin if hazards.get('left') == 'cliff' else margin
        r_margin = cliff_margin if hazards.get('right') == 'cliff' else margin
        return (x < left - l_margin and 'left' not in merged) or (x > right + r_margin and 'right' not in merged)

    @property
    def flower_point(self):
        return getattr(self.plan, 'flower_point', None) or self.plan.point

    def at_flower(self, x):
        point = self.flower_point
        if point is None or x is None:
            return False
        return abs(x-point.x) <= self.plan.flower_tolerance_px

    def flower_waiting(self, x):
        """已经到过吃花位、正在等花，且离吃花位不超过等待半径（被撞开也还在神圣祈祷范围里）。"""
        point = self.flower_point
        if self.state != 'flower' or not self.flower_arrived or point is None or x is None or not math.isfinite(x):
            return False
        return abs(x-point.x) <= max(self.flower_stay_px, float(self.plan.flower_tolerance_px or 0.))

    def _after_chase(self, x, now=None):
        """追完已在站点容差内就直接站定（11-04 实测：85 次追完有 41 次已在容差内，仍派了一小段回站点的行走）。

        11-18：追完离站点远、但下一波刷新比走回去还快到时，原地等这一波（新怪多半又要追），刷出来过 wave_settle_s
        还没有要追的才回站点。11-17 长测追完回站点 4051 次，有 26% 走到一半来了新怪又掉头。"""
        if not self.anchor_on or self.at_point(x, self.return_px):
            return 'hold' if self.anchor_on else self.home_state
        left = self.waves.time_to_next(now) if now is not None and self.wave_wait else None
        if left is not None and self.anchor_x is not None and math.isfinite(x):
            walk_s = abs(x-self.anchor_x)/self.walk_speed+self.wave_walk_margin_s
            if left <= walk_s:
                settle = (self._wave_settle_sampler.seconds('wave_settle', self.wave_settle_s)
                          if self._wave_settle_sampler is not None else self.wave_settle_s)
                self.recenter_after = now + left + settle
                self.events.append({'timestamp': now, 'kind': 'recenter_wait', 'x': round(x, 1),
                                    'wave_in_s': round(left, 2), 'walk_s': round(walk_s, 2)})
                return 'hold'
        return self.home_state

    def _note_hurt_stay(self, now, x):
        """因附近有残怪而没回站点：每段只记一次事件（hurt_stay），用来统计。"""
        if now-getattr(self, '_hurt_stay_at', -1e9) > 1.:
            self.hurt_stays = getattr(self, 'hurt_stays', 0)+1
            self.events.append({'timestamp': now, 'kind': 'hurt_stay', 'state': self.state, 'x': round(x, 1)})
        self._hurt_stay_at = now

    def _leave_chase(self, now, reason, record=True):
        if self.chase_started is not None and record:
            self.events.append({'timestamp': now, 'kind': 'chase_end', 'result': reason,
                                'seconds': round(now-self.chase_started, 2)})
        self.chase_started, self.chase_goal, self.chase_walking, self.replan = None, None, False, None
        self.engaged_in_chase = False
        self._engage_hold_cur = None
        self.session.finish(now)

    def _start_chase(self, plan, x, now, reason, urgent=False):
        if urgent:
            self.urgent_chases += 1
        self.session.start(plan, x, now)
        if self.chase_started is None:
            self.chase_started = now
            self.events.append({'timestamp': now, 'kind': 'chase_start', 'x': round(x, 1), 'reason': reason,
                                'urgent': bool(urgent),
                                'state': self.state, **plan.brief(x)})
        self._enter('chase', now, reason)
        self.chase_goal, self.chase_walking, self.replan = plan.goal_x, True, None
        self._engage_hold_cur = None
        self.walk_started = now
        self._replan_after_cur = (
            self._replan_after_sampler.seconds('replan_after', float(self.opts['replan_after_s']))
            if self._replan_after_sampler is not None else float(self.opts['replan_after_s'])
        )
        return ('walk', plan.goal_x, CHASE_OWNER)

    def update(self, now, *, on_platform, x, engaged, busy, cancellable=False, owner=None,
               chase_plan=None, flower_due=False, blind_step=None, urgent=False, flower_urgent=False,
               hurt_near=False):
        """每 tick 调用一次。chase_plan 为本拍算出的追击落点（追击关时传 None）；flower_due 为吃花是否到时；
        flower_urgent 为是否快放花了（必须回到吃花位，不管框里的怪）；
        blind_step 为盲区退步的落点 x（只在站点上站着、没怪可打时由战斗循环给出）；
        hurt_near：同层附近有挨过打还活着的怪（残怪）——不收工追击、不回站点，先等它回来或去补完。"""
        if self.state == 'hold':
            self.hold_s += max(0., now-self._last_update)
        self._last_update = now
        if engaged:
            self.last_engaged = now
        if not on_platform:
            if self.state in ('chase', 'flower'):
                self._leave_chase(now, 'off_platform', record=self.state == 'chase')
                self._enter(self.home_state, now, 'off_platform')
            elif self.state == 'hold':
                self._enter('recenter', now, 'off_platform')
            return None

        # ---- 吃花：优先于追击和回位；吃花位不是站点时，吃到后由下面的 flower_done 回站点 ----
        point = self.flower_point
        if flower_due and point is not None:
            if self.state != 'flower':
                if busy:
                    return 'cancel' if cancellable and owner != FLOWER_OWNER else None
                if self.state == 'chase':
                    self._leave_chase(now, 'flower')
                self._enter('flower', now, 'flower_due')
            if self.at_flower(x):
                self.flower_arrived = True
            if busy or self.at_flower(x):
                return None
            if not self.flower_arrived:
                return ('walk', self.flower_goal_x, FLOWER_OWNER)
            # 在吃花位等花时被撞开（11-18 用户：被撞飞先打怪，不急着移动；有瞬移，回去很快）：
            # 等待半径以内原地接着打；超出后等框里的怪打完、idle_s 内没再打才回去；快放花时不管怪直接回
            if self.flower_waiting(x):
                # 在吃花等待半径内若刚把残怪冰冻推到框外，且补刀落点仍在吃花半径内，顺势迈一小步补完再等花
                if (not flower_urgent and not engaged and chase_plan is not None
                        and getattr(chase_plan, 'hurt', 0) > 0
                        and abs(chase_plan.goal_x - point.x) <= max(self.flower_stay_px, float(self.plan.flower_tolerance_px or 0.))):
                    return ('walk', chase_plan.goal_x, CHASE_OWNER)
                return None
            if flower_urgent:
                return ('walk', self.flower_goal_x, FLOWER_OWNER)
            idle = not engaged and self._idle_elapsed(now, self.last_engaged, 'flower')
            return ('walk', self.flower_goal_x, FLOWER_OWNER) if idle else None
        if self.state == 'flower':
            if busy:
                return 'cancel' if cancellable else None
            # 吃完花附近还有残怪：先站定打完（hold 里 hurt_near 不会回站点），不直接走回站点
            # （11-25 22:12：有残怪仍回站点的 16 次里 7 次是吃完花就走）
            # 12-04：配了 linger_s 时吃完花自然在吃花位滞留一小会儿再回站点
            linger = self._flower_linger.seconds('linger', 0.0) if self._flower_linger is not None else 0.0
            if linger > 0 and self.anchor_on and not self.at_point(x, self.return_px):
                self.recenter_after = max(self.recenter_after, now + linger)
                self._enter('hold', now, 'flower_done')
            else:
                stay = (self.anchor_on and self.at_point(x, self.return_px)) or (hurt_near and self.anchor_on)
                self._enter('hold' if stay else self.home_state, now, 'flower_done')

        # ---- 被撞出追怪范围：不管框里有没有怪，走回站点（11-04 长测：站着打、被连续撞退 13 秒掉下左边缘）；
        #      途中只打路线前方的怪、打完接着走，身后的不打（11-08）----
        if self.anchor_on and not busy and self.state in ('hold', 'chase') and self.pushed_out(x):
            if self.state == 'chase':
                self._leave_chase(now, 'pushed_out')
            self._enter('recenter', now, 'pushed_out')
            return None

        # ---- 盲区退步：站着时怪卡在贴身打不到的地方，退一步拉开距离（不开追怪也做）----
        if blind_step is not None and self.state == 'hold' and not busy and not engaged:
            self.blind_steps += 1
            self.blind_until = now+self.blind_hold_s
            return ('walk', float(blind_step), BLIND_OWNER)

        # ---- 追击 ----
        if self.state == 'chase':
            if engaged:
                self.engaged_in_chase = True
                if self.chase_walking:
                    self.chase_engaged += 1
                    self.events.append({'timestamp': now, 'kind': 'chase_engage',
                                        'seconds': round(now-(self.chase_started or now), 2)})
                self.session.engaged(now)
                self.chase_walking = False
                if self._engage_hold_cur is None:
                    default_eh = float(self.opts['engage_hold_s'])
                    self._engage_hold_cur = (
                        self._engage_hold_sampler.seconds('engage', default_eh)
                        if self._engage_hold_sampler is not None else default_eh
                    )
                self.hold_until = now + self._engage_hold_cur     # 停下打完这一下再考虑下一段
                # 进框即停：怪进了技能框就松方向键原地打，不必走完（§4.3）
                return 'cancel' if busy and owner == CHASE_OWNER and cancellable else None
            self._engage_hold_cur = None
            if (not self.engaged_in_chase and self.chase_started is not None
                    and now-self.chase_started > self.opts['respawn_s']):
                # 一轮刷新的时间还没追到：下一波已经在刷了，不追了（MOB_CHASE §4.5）
                if busy:
                    return 'cancel' if cancellable and owner == CHASE_OWNER else None
                self.chase_failed += 1
                self._leave_chase(now, 'timeout')
                self._enter(self._after_chase(x, now), now, 'chase_timeout')
                return None
            if busy:
                # 只有怪跑得比原落点更远、且这段已走了一阵才重派；落点变近交给进框即停，避免频繁松按方向键
                direction = 1 if (self.chase_goal or x) >= x else -1
                if (chase_plan is not None and self.chase_goal is not None
                        and (chase_plan.goal_x-self.chase_goal)*direction > self.opts['replan_px']
                        and now-(self.walk_started or now) >= self._replan_after_cur):
                    self.replan = chase_plan
                    return 'cancel' if cancellable and owner == CHASE_OWNER else None
                return None
            if self.chase_walking:
                self.chase_walking = False
                self.session.arrived(now)
            if self.session.check_arrival(now):
                self.chase_failed += 1
                self.events.append({'timestamp': now, 'kind': 'chase_miss',
                                    'targets': list(self.session.targets)})
            plan = self.replan or chase_plan
            self.replan = None
            # 进框停下后的 engage_hold_s 只用来等近处的怪自己走进来；目标够远就直接走下一段
            # （框里的怪已打完才会有落点；技能后摇没做完时战斗循环本来就不派行走）
            if (plan is not None and (now >= self.hold_until or urgent or self.session.far(plan)
                                      or getattr(plan, 'hurt', 0) > 0)
                    and self.session.allows(plan, x, now, urgent)):
                return self._start_chase(plan, x, now, 'mob_on_platform', urgent)
            quiet = self._idle_elapsed(now, self.last_engaged, 'engaged')
            if quiet and self._idle_elapsed(now, self.since, 'since') and self.session.arrived_at is None:
                if hurt_near:
                    self._note_hurt_stay(now, x)
                    return None
                self._leave_chase(now, 'done')
                self._enter(self._after_chase(x, now), now, 'chase_done')
            return None

        if (chase_plan is not None and self.plan.chase and not engaged
                and self.session.allows(chase_plan, x, now, urgent)):
            if busy:
                return 'cancel' if cancellable and owner != CHASE_OWNER else None
            return self._start_chase(chase_plan, x, now, 'mob_on_platform', urgent)

        # ---- 没怪时：回定点 / 继续巡逻 ----
        if self.state == 'recenter':
            if not busy and self.at_point(x):
                self._enter('hold', now, 'arrived')
            return None
        if (self.state == 'hold' and not busy and not self.at_point(x, self.return_px) and now >= self.blind_until
                and now >= self.recenter_after):
            idle = not engaged and self._idle_elapsed(now, self.last_engaged, 'engaged')
            # 追怪关：被撞开就立刻走回站点，路上前方有怪停步打完再走（用户 11-03、11-08）；追怪开时先把眼前的怪打完
            if idle and hurt_near and self.plan.chase:
                self._note_hurt_stay(now, x)
            elif idle or not self.plan.chase:
                self._enter('recenter', now, 'drifted')
        return None

    def status(self, now):
        return dict(self.plan.summary(), state=self.state, anchor_on=self.anchor_on,
                    recenter_count=self.recenters, chase_count=self.chases,
                    chase_engaged=self.chase_engaged, chase_failed=self.chase_failed, blind_steps=self.blind_steps,
                    hold_s=round(self.hold_s, 1), kills=dict(self.kills))
