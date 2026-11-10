"""合并后的「单平台」模式（docs/backlog/MOB_CHASE.md §4.0）：纯状态机，不按键、不读画面，只决定下一步。

始终守站点（hold / recenter，MOB_CHASE §4.11）；看到打不到的怪就追（chase，开关），吃花到时去吃花位等
（flower，开关；吃花位与站点分开，用户 11-04），吃到后回站点。patrol 状态只给没有站点的旧计划用。

update() 返回给战斗循环的指令：None、'cancel'（取消当前行走）、('walk', x, owner)（派发同平台行走，owner 为
'anchor_chase'、'flower' 或 'blind_step'）。掉落回归由战斗循环负责；这里只把「不在平台上」视为暂停追击。
"""
from __future__ import annotations

import math

from src.combat.chase import ChaseSession, chase_settings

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
        self.hold_until = 0.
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
        if state == 'recenter':
            self.recenters += 1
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
        """被撞出追怪范围超过 edge_return_px（那一侧没有合并小台阶，掉下去就是真跌落）。"""
        if x is None or not math.isfinite(x):
            return False
        left, right = self.plan.chase_bounds
        merged = {s.side for s in getattr(self.plan, 'merged_steps', ())}
        margin = float(self.opts['edge_return_px'])
        return (x < left-margin and 'left' not in merged) or (x > right+margin and 'right' not in merged)

    @property
    def flower_point(self):
        return getattr(self.plan, 'flower_point', None) or self.plan.point

    def at_flower(self, x):
        point = self.flower_point
        if point is None or x is None:
            return False
        return abs(x-point.x) <= self.plan.flower_tolerance_px

    def _after_chase(self, x):
        """追完已在站点容差内就直接站定（11-04 实测：85 次追完有 41 次已在容差内，仍派了一小段回站点的行走）。"""
        return 'hold' if self.anchor_on and self.at_point(x, self.return_px) else self.home_state

    def _leave_chase(self, now, reason, record=True):
        if self.chase_started is not None and record:
            self.events.append({'timestamp': now, 'kind': 'chase_end', 'result': reason,
                                'seconds': round(now-self.chase_started, 2)})
        self.chase_started, self.chase_goal, self.chase_walking, self.replan = None, None, False, None
        self.engaged_in_chase = False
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
        self.walk_started = now
        return ('walk', plan.goal_x, CHASE_OWNER)

    def update(self, now, *, on_platform, x, engaged, busy, cancellable=False, owner=None,
               chase_plan=None, flower_due=False, blind_step=None, urgent=False):
        """每 tick 调用一次。chase_plan 为本拍算出的追击落点（追击关时传 None）；flower_due 为吃花是否到时；
        blind_step 为盲区退步的落点 x（只在站点上站着、没怪可打时由战斗循环给出）。"""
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
            if busy or self.at_flower(x):
                return None
            return ('walk', point.x, FLOWER_OWNER)
        if self.state == 'flower':
            if busy:
                return 'cancel' if cancellable else None
            self._enter('hold' if self.anchor_on and self.at_point(x, self.return_px) else self.home_state, now, 'flower_done')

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
                self.hold_until = now+self.opts['engage_hold_s']     # 停下打完这一下再考虑下一段
                # 进框即停：怪进了技能框就松方向键原地打，不必走完（§4.3）
                return 'cancel' if busy and owner == CHASE_OWNER and cancellable else None
            if (not self.engaged_in_chase and self.chase_started is not None
                    and now-self.chase_started > self.opts['respawn_s']):
                # 一轮刷新的时间还没追到：下一波已经在刷了，不追了（MOB_CHASE §4.5）
                if busy:
                    return 'cancel' if cancellable and owner == CHASE_OWNER else None
                self.chase_failed += 1
                self._leave_chase(now, 'timeout')
                self._enter(self._after_chase(x), now, 'chase_timeout')
                return None
            if busy:
                # 只有怪跑得比原落点更远、且这段已走了一阵才重派；落点变近交给进框即停，避免频繁松按方向键
                direction = 1 if (self.chase_goal or x) >= x else -1
                if (chase_plan is not None and self.chase_goal is not None
                        and (chase_plan.goal_x-self.chase_goal)*direction > self.opts['replan_px']
                        and now-(self.walk_started or now) >= self.opts['replan_after_s']):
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
            if (plan is not None and (now >= self.hold_until or urgent or self.session.far(plan))
                    and self.session.allows(plan, x, now, urgent)):
                return self._start_chase(plan, x, now, 'mob_on_platform', urgent)
            quiet = self.last_engaged is None or now-self.last_engaged >= self.idle_s
            if quiet and now-self.since >= self.idle_s and self.session.arrived_at is None:
                self._leave_chase(now, 'done')
                self._enter(self._after_chase(x), now, 'chase_done')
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
        if self.state == 'hold' and not busy and not self.at_point(x, self.return_px) and now >= self.blind_until:
            idle = not engaged and (self.last_engaged is None or now-self.last_engaged >= self.idle_s)
            # 追怪关：被撞开就立刻走回站点，路上前方有怪停步打完再走（用户 11-03、11-08）；追怪开时先把眼前的怪打完
            if idle or not self.plan.chase:
                self._enter('recenter', now, 'drifted')
        return None

    def status(self, now):
        return dict(self.plan.summary(), state=self.state, anchor_on=self.anchor_on,
                    recenter_count=self.recenters, chase_count=self.chases,
                    chase_engaged=self.chase_engaged, chase_failed=self.chase_failed, blind_steps=self.blind_steps,
                    hold_s=round(self.hold_s, 1), kills=dict(self.kills))
