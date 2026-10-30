"""单平台定点（docs/specs/M8_ANCHOR_PATROL_SPEC.md §2）的纯状态机：不按键、不读画面，只决定下一步。

状态：
  hold      站在定点容差内，不移动，范围内有怪原地施法
  recenter  无怪且偏离定点超过容差（或不在平台上）时走回定点，途中照常施法
  chase     同平台小步追（开关）：走到刚好打得到平台上范围外怪物的位置
  sweep     定时巡逻：按固定平台端点完整往返 sweep_laps 圈，完成后回定点

update() 返回给战斗循环的指令：None、'anchor'（路线点切回定点）、'sweep'（切到两端点）、
'cancel'（取消当前行走以便开始定时巡逻）、('chase', x)（派发同平台行走）。
掉落回归由战斗循环的 _patrol_watch 负责；这里只把“不在平台上”视为需要移动。
"""
import math

from src.combat.patrol.route import anchor_settings, skill_half_width

STATES = ('hold', 'recenter', 'chase', 'sweep')


class AnchorPatrol:
    def __init__(self, plan, cfg, now):
        opts = anchor_settings(cfg)
        self.plan = plan
        self.idle_s = float(opts.get('idle_s', 1.))
        self.max_defer_s = float(opts.get('max_defer_s', 5.))
        self.chase_margin_px = float(opts.get('chase_margin_px', 20.))
        self.half_width = skill_half_width(cfg)
        self.state, self.since = 'recenter', now
        self.next_sweep_at = now+plan.interval_s
        self.deferred_since = None
        self.last_engaged = None
        self.sweeps = self.recenters = self.chases = self.deferrals = 0
        self.sweep_arrivals = 0
        self.sweep_started = None
        self.hold_s = 0.
        self.kills = dict.fromkeys(STATES, 0)
        self._last_update = now
        self.events = []

    @property
    def anchor_x(self):
        return self.plan.point.x

    @property
    def sweep_target(self):
        """每圈左右两端各到一次：N 圈=2N 次端点到达；随后走回定点，总路程约等于 N 次往返。"""
        return 2*self.plan.sweep_laps

    @property
    def sweep_complete(self):
        return self.state == 'sweep' and self.sweep_arrivals >= self.sweep_target

    @property
    def moves(self):
        """是否允许按路线点派发移动（定点或巡逻端点）；chase 的行走由 update 直接给出。"""
        return self.state in ('recenter', 'sweep')

    def _enter(self, state, now, reason):
        previous, self.state, self.since = self.state, state, now
        if state == 'recenter':
            self.recenters += 1
        elif state == 'chase':
            self.chases += 1
        self.events.append({'timestamp': now, 'kind': 'anchor_state', 'from': previous, 'to': state,
                            'reason': reason})

    def shift(self, seconds):
        """测谎等暂停期间冻结计时：暂停多久，下次巡逻就顺延多久。"""
        if seconds > 0:
            self.next_sweep_at += seconds
            if self.deferred_since is not None:
                self.deferred_since += seconds
            self._last_update += seconds

    def set_sweep_points(self, points):
        """防击落运行时加收后端点变化；间隔仍按原往返估计，不重新计时。"""
        self.plan.sweep_points = list(points)

    def on_arrival(self, point):
        if self.state == 'sweep' and point in self.plan.sweep_points:
            self.sweep_arrivals += 1

    def note_kill(self):
        self.kills[self.state] += 1

    def begin_return(self, now):
        """意外掉落终止本轮扫荡；由外层导航回站位后再重新计时。"""
        if self.state == 'sweep':
            self.events.append({'timestamp': now, 'kind': 'anchor_sweep_aborted',
                                'reason': 'off_platform', 'arrivals': self.sweep_arrivals})
        self.sweep_arrivals = 0
        self.sweep_started = self.deferred_since = None
        self._enter('recenter', now, 'off_platform')

    def finish_return(self, now):
        self.next_sweep_at = now+self.plan.interval_s
        self.last_engaged = None
        self._last_update = now
        self._enter('hold', now, 'returned')

    def chase_target(self, x, mobs):
        """范围外、在本平台上的怪：走到它前方技能半宽-余量处；已足够近或无目标返回None。"""
        lo, hi = self.plan.bounds
        reach = max(0., self.half_width-self.chase_margin_px)
        best = None
        for mx in mobs:
            if not lo-reach <= mx <= hi+reach:
                continue
            side = 1 if mx >= x else -1
            target = min(max(mx-side*reach, lo), hi)
            if best is None or abs(target-x) < abs(best-x):
                best = target
        return best

    def _due(self, now):
        return math.isfinite(self.next_sweep_at) and now >= self.next_sweep_at

    def update(self, now, *, on_platform, x, engaged, busy, cancellable=False, chase=(), reposition=None):
        """每 tick 调用一次。chase 为同平台范围外怪物的 x 列表（开关关闭时传空）；
        reposition 为站在绳顶禁施法区时的最近可施法位置（cast_reposition_x），None 表示可以施法。"""
        if self.state == 'hold':
            self.hold_s += max(0., now-self._last_update)
        self._last_update = now
        if engaged:
            self.last_engaged = now
        if self.state == 'sweep':
            if self.sweep_complete:
                self.sweeps += 1
                self.next_sweep_at = now+self.plan.interval_s
                self.events.append({'timestamp': now, 'kind': 'anchor_sweep_done', 'sweeps': self.sweeps,
                                    'seconds': round(now-self.sweep_started, 3),
                                    'kills': self.kills['sweep']})
                self._enter('recenter', now, 'sweep_done')
                return 'anchor'
            return None
        if self._due(now):
            waited = 0. if self.deferred_since is None else now-self.deferred_since
            if engaged and waited < self.max_defer_s:
                if self.deferred_since is None:
                    self.deferred_since = now
                    self.deferrals += 1
                    self.events.append({'timestamp': now, 'kind': 'anchor_sweep_deferred',
                                        'max_defer_s': self.max_defer_s})
            elif busy:
                return 'cancel' if cancellable else None
            else:
                self.sweep_arrivals = 0
                self.sweep_started = now
                self.events.append({'timestamp': now, 'kind': 'anchor_sweep_start', 'sweeps': self.sweeps,
                                    'laps': self.plan.sweep_laps,
                                    'deferred_s': round(waited, 3), 'forced': bool(engaged)})
                self.deferred_since = None
                self._enter('sweep', now, 'interval')
                return 'sweep'
        if reposition is not None and not busy and on_platform and self.state in ('hold', 'recenter'):
            # 绳顶附近按键会抓绳，施法门控在这里一律不打；不能停在禁施法区里站着不攻击。
            self._enter('chase', now, 'rope_clear')
            return ('chase', reposition)
        if self.state == 'recenter':
            if not busy and on_platform and abs(x-self.anchor_x) <= self.plan.tolerance_px:
                self._enter('hold', now, 'arrived')
            return None
        if self.state == 'chase':
            if not busy:
                self._enter('hold', now, 'chase_done')
            return None
        if not on_platform:
            self._enter('recenter', now, 'off_platform')
            return None
        if busy or engaged:
            return None
        target = self.chase_target(x, chase) if self.plan.chase_on_platform and chase else None
        if target is not None and abs(target-x) > self.chase_margin_px:
            self._enter('chase', now, 'mob_on_platform')
            return ('chase', target)
        idle = self.last_engaged is None or now-self.last_engaged >= self.idle_s
        if idle and abs(x-self.anchor_x) > self.plan.tolerance_px:
            self._enter('recenter', now, 'drifted')
        return None

    def status(self, now):
        due = self.next_sweep_at-now if math.isfinite(self.next_sweep_at) else None
        return dict(self.plan.summary(), state=self.state,
                    next_sweep_in_s=None if due is None else round(max(0., due), 1),
                    sweeps=self.sweeps, recenter_count=self.recenters, chase_count=self.chases,
                    deferrals=self.deferrals, hold_s=round(self.hold_s, 1),
                    sweep_progress=[self.sweep_arrivals, self.sweep_target] if self.state == 'sweep' else None,
                    kills=dict(self.kills))
