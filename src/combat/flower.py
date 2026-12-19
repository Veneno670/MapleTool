"""吃花（docs/backlog/MOB_CHASE.md §4.9）：队友每约 2 分钟自动放神圣祈祷，人要提前回定点等，吃到再走。

纯状态机：输入状态栏读数（BuffReading）与是否站在点上，输出是否该去 / 留在点上。不按键、不读画面。
按读到的剩余时间出发，不靠自己计时（队友 11-03 实测在剩约 2.7 秒时重放，间隔 117.4 秒，不是严格 120 秒）。
"""
from __future__ import annotations

DEFAULTS = {'enabled': False, 'lead_s': 15., 'max_wait_s': 30., 'retry_s': 20., 'absent_wait_s': 125.,
            'tolerance_px': None, 'stay_px': 100., 'return_before_s': 5.,
            'refresh_low_s': 25., 'refresh_high_s': 90., 'confirm_reads': 2, 'duration_s': 120.,
            'probe_interval_s': 150., 'probe_wait_s': 30.,
            'lead_jitter': None, 'max_wait_range_s': None, 'retry_range_s': None,
            'absent_wait_range_s': None, 'probe_interval_range_s': None, 'probe_wait_range_s': None}


def _lead_triple(lead_s: float, jitter_cfg) -> tuple[float, float, float] | None:
    """以用户配置的 lead_s 为偏右对数正态中位数，生成安全的 [下限, 中位, 上限]（秒）。"""
    med = max(0., float(lead_s))
    if med <= 0. or not isinstance(jitter_cfg, dict) or not jitter_cfg.get('enabled', False):
        return None
    low_ratio = float(jitter_cfg.get('low_ratio', 0.62))
    low_floor = float(jitter_cfg.get('low_floor_s', 3.5))
    high_ratio = float(jitter_cfg.get('high_ratio', 2.25))
    high_min_add = float(jitter_cfg.get('high_min_add_s', 7.0))
    lo = min(med, max(0., med * low_ratio))
    if med >= low_floor:
        lo = min(med, max(lo, low_floor))
    hi = max(med * high_ratio, med + high_min_add)
    if hi <= lo or med <= lo:
        return None
    return (round(lo, 3), round(med, 3), round(hi, 3))


def _valid_triple(val) -> tuple[float, float, float] | None:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        lo, med, hi = (float(v) for v in val)
        if 0. <= lo <= med <= hi and hi > lo:
            return (lo, med, hi)
    return None


class BuffClock:
    """把逐次读数合成一个只随时间走的倒计时。

    单次读数按灰行数算，一行约 3.75 秒（120/32），会在 48→49→42 之间跳。变灰边界每跨过一行的那一刻，
    剩余正好是「加成时长 − 行数×每行秒数」：连续两次读到新行数就用那一刻对时；对时之前用格子中点估。
    刷新（估出的到期时刻突然推后 20 秒以上）或图标消失时重新开始。
    """

    def __init__(self, duration_s, rows=32, read_interval_s=.5):
        self.duration, self.rows = float(duration_s), int(rows)
        self.step = self.duration/self.rows
        self.read_interval = float(read_interval_s)
        self.expiry = None
        self.dark = None
        self.pending = None            # (新行数, 第一次读到的时刻)
        self.synced = False
        self.last_read = None

    def remaining(self, now):
        return None if self.expiry is None else max(0., self.expiry-now)

    def update(self, now, reading):
        """返回平滑后的剩余秒数；reading 为 None 时按时间走，图标不在返回 0。"""
        if reading is None:
            return self.remaining(now)
        previous_read, self.last_read = self.last_read, now
        if not reading.found:
            self.expiry, self.dark, self.pending, self.synced = None, None, None, False
            return 0.
        rows = int(reading.dark_rows)
        coarse = now+max(0., reading.remaining_s-self.step/2)     # 这一行里的平均剩余
        if self.expiry is None or coarse > self.expiry+20.:
            self.expiry, self.dark, self.pending, self.synced = coarse, rows, None, False
            return self.remaining(now)
        if rows == self.dark+1:
            if self.pending is not None and self.pending[0] == rows:
                # 边界在上一次读数之后、第一次读到新行数之前跨过：取中间
                gap = min(self.read_interval, self.pending[2]) if len(self.pending) > 2 else self.read_interval
                self.expiry = self.pending[1]-gap/2+reading.remaining_s
                self.dark, self.pending, self.synced = rows, None, True
            else:
                gap = self.read_interval if previous_read is None else now-previous_read
                self.pending = (rows, now, gap)
        elif rows == self.dark:
            self.pending = None
            if not self.synced:
                self.expiry = .8*self.expiry+.2*coarse
        elif rows > self.dark+1 and not self.synced:
            self.expiry, self.dark, self.pending = coarse, rows, None
        # 行数变少或跳得太多（闪烁、遮挡）：不改，倒计时照常走
        return self.remaining(now)


def flower_settings(cfg, overrides=None):
    base = {**DEFAULTS, **(cfg.get('patrol_route', {}).get('flower') or {})}
    # 标量覆写（如单元测试显式指定 max_wait_s=30）且未同时给对应区间时，清除默认区间避免静默忽略标量
    scalar_to_range = {
        'max_wait_s': 'max_wait_range_s',
        'retry_s': 'retry_range_s',
        'absent_wait_s': 'absent_wait_range_s',
        'probe_interval_s': 'probe_interval_range_s',
        'probe_wait_s': 'probe_wait_range_s',
    }
    ov = overrides or {}
    for key, value in ov.items():
        if value is not None:
            base[key] = value
        elif key in base and key.endswith('_range_s'):
            base[key] = None
    for sk, rk in scalar_to_range.items():
        if sk in ov and ov[sk] is not None and rk not in ov:
            base[rk] = None
    return base


class FlowerSchedule:
    """状态：idle（不用管）/ due（该去或正在点上等）/ inactive（队友不在，暂停吃花，照常追怪巡逻）。

    - 剩余 ≤ lead_s + 走回去要的时间 → due；
    - 在点上看到剩余从低于 refresh_low_s 跳到高于 refresh_high_s（或图标从无到有），连续 confirm_reads 次 → 吃到，回 idle；
    - 剩余归零（图标不在）后在点上等满 max_wait_s 还没刷新 → 记错过、回 idle；之后图标仍不在，每 retry_s 再去等一次；
    - 图标不在时在点上累计等满 absent_wait_s（默认 125s = 队友一轮约 117s + 余量）还没出现 → inactive：
      开始运行时身上就没有（用户 11-03：可能没有队友），或中途队友不再放。图标重新出现就恢复。
    - inactive 时每 probe_interval_s 回吃花位探一次、在点上等 probe_wait_s（用户 11-04：队友掉线几分钟再回来，
      放花时人若追怪跑出神圣祈祷范围 ±300px，就一直读不到图标、永远不恢复）。间隔 150s 不是 120s 的整数倍，
      每次探的时刻相对队友放花错开 30s，约 4 次（10 分钟）内一定碰上一次放花；探到即恢复。
    """

    def __init__(self, opts, now, rng=None):
        self.opts = dict(opts)
        self.state = 'idle'
        self.since = now
        self.low_seen = False          # 本轮见过「快到期 / 不在」
        self.confirm = 0
        self.expired_at = None         # 在点上等待时看到图标不在的时刻
        self.retry_at = None
        self.remaining = None
        self.clock = BuffClock(self.opts['duration_s'])
        self.seen_buff = False          # 本次运行见过神圣祈祷图标
        self.absent_waited = 0.         # 图标不在时在点上累计等了多久
        self.probing = False            # inactive 期间回吃花位探一次
        self.probe_at = None
        self.probe_waited = 0.
        self.probes = 0
        self._last_update = None
        self.got = self.missed = 0
        self.events = []
        self._lead_sampler = None
        self._lead_extra_sampler = None
        self._timing_sampler = None
        lead_tri = _lead_triple(self.opts['lead_s'], self.opts.get('lead_jitter'))
        if lead_tri is not None:
            from src.input.humanize import HoldSampler
            sigma = float((self.opts.get('lead_jitter') or {}).get('sigma', 0.65))
            self._lead_sampler = HoldSampler({'lead': tuple(v * 1000.0 for v in lead_tri)}, sigma, rng=rng)
        else:
            extra_tri = _valid_triple(self.opts.get('lead_extra_s'))
            if extra_tri is not None:
                from src.input.humanize import HoldSampler
                self._lead_extra_sampler = HoldSampler({'lead_extra': tuple(v * 1000.0 for v in extra_tri)}, 0.5, rng=rng)
        timing_ranges = {}
        for opt_key, name in (('max_wait_range_s', 'max_wait'),
                              ('retry_range_s', 'retry'),
                              ('absent_wait_range_s', 'absent_wait'),
                              ('probe_interval_range_s', 'probe_interval'),
                              ('probe_wait_range_s', 'probe_wait')):
            tri = _valid_triple(self.opts.get(opt_key))
            if tri is not None:
                timing_ranges[name] = tuple(v * 1000.0 for v in tri)
        if timing_ranges:
            from src.input.humanize import HoldSampler
            self._timing_sampler = HoldSampler(timing_ranges, 0.5, rng=rng)
        self._lead_s = self._sample_lead()
        self._max_wait_s = self._sample_timing('max_wait', float(self.opts['max_wait_s']))
        self._absent_wait_s = self._sample_timing('absent_wait', float(self.opts['absent_wait_s']))
        self._probe_wait_s = self._sample_timing('probe_wait', float(self.opts['probe_wait_s']))

    def _sample_lead(self) -> float:
        base = float(self.opts['lead_s'])
        if self._lead_sampler is not None:
            return self._lead_sampler.seconds('lead', base)
        extra = (self._lead_extra_sampler.seconds('lead_extra', 0.0)
                 if self._lead_extra_sampler is not None else 0.0)
        return base + extra

    def _sample_timing(self, name: str, default_s: float) -> float:
        if self._timing_sampler is not None and name in self._timing_sampler.ranges:
            return self._timing_sampler.seconds(name, default_s)
        return float(default_s)

    def _event(self, now, kind, **extra):
        self.events.append({'timestamp': now, 'kind': kind, **extra})

    def update(self, now, reading, *, at_point, travel_s, x=None):
        """reading 为 None 表示本拍没读到画面（沿用上次的剩余，按时间扣减）。返回是否 due。"""
        remaining = self.clock.update(now, reading)
        remaining = 0. if remaining is None else remaining
        previous, self.remaining = self.remaining, remaining
        dt = 0. if self._last_update is None else min(1., max(0., now-self._last_update))
        self._last_update = now
        if reading is not None and reading.found:
            if self.absent_waited > 0.:
                self._absent_wait_s = self._sample_timing('absent_wait', float(self.opts['absent_wait_s']))
            self.seen_buff, self.absent_waited = True, 0.
            if self.state == 'inactive' or self.probing:
                self._event(now, 'flower_active', remaining_s=round(remaining, 1), probe=self.probing)
                # 探点时看到刚放的花：留在 due，按下面的刷新确认记为吃到；不是刚放的（路上进了范围）就照常
                if self.state == 'inactive' or remaining < self.opts['refresh_high_s']:
                    self.state, self.since, self.retry_at = 'idle', now, None
                self.probing, self.probe_at = False, None
        if self.state == 'inactive':
            if self.probe_at is None or now < self.probe_at:
                return False
            self.probing, self.probe_waited, self.probes = True, 0., self.probes+1
            self._probe_wait_s = self._sample_timing('probe_wait', float(self.opts['probe_wait_s']))
            self.state, self.since = 'due', now
            self.low_seen, self.confirm, self.expired_at = True, 0, None
            self._event(now, 'flower_probe', count=self.probes, x=None if x is None else round(x, 1),
                        travel_s=round(travel_s, 2), wait_limit_s=round(self._probe_wait_s, 1))
            return True
        lead = self._lead_s+max(0., travel_s)
        if self.state == 'idle':
            waiting_retry = self.retry_at is not None and now < self.retry_at and remaining <= 0.
            if remaining > lead:
                self.retry_at = None
            elif not waiting_retry:
                self.state, self.since = 'due', now
                self.low_seen, self.confirm, self.expired_at = remaining <= self.opts['refresh_low_s'], 0, None
                self._max_wait_s = self._sample_timing('max_wait', float(self.opts['max_wait_s']))
                self._event(now, 'flower_depart', remaining_s=round(remaining, 1),
                            lead_s=round(self._lead_s, 2),
                            x=None if x is None else round(x, 1), travel_s=round(travel_s, 2))
            return self.state == 'due'
        # due：去点上 / 在点上等
        if reading is not None and reading.found and remaining <= self.opts['refresh_low_s']:
            self.low_seen = True
        if reading is not None and not reading.found:
            self.low_seen = True
        refreshed = (reading is not None and reading.found and self.low_seen
                     and remaining >= self.opts['refresh_high_s'])
        if refreshed:
            self.confirm += 1
            if self.confirm == 1:
                self.before_refresh = previous       # 第一次看到刷新时，上一拍才是刷新前的剩余
            if self.confirm >= self.opts['confirm_reads']:
                self.got += 1
                before = getattr(self, 'before_refresh', None)
                self._event(now, 'flower_got', waited_s=round(now-self.since, 2),
                            before_s=None if before is None else round(before, 1), after_s=round(remaining, 1))
                self.state, self.since, self.retry_at = 'idle', now, None
                self._lead_s = self._sample_lead()
                return False
            return True
        if reading is not None:
            self.confirm = 0
        if self.probing:
            if at_point:
                self.probe_waited += dt
            # 走不到吃花位（被挡、掉落）也不一直耗着：从出发算最多再多给 60s
            if (self.probe_waited >= self._probe_wait_s
                    or now-self.since >= self._probe_wait_s+60.):
                self._event(now, 'flower_probe_end', waited_s=round(self.probe_waited, 1))
                self._pause(now, self.since)                 # 起点到起点按偏右随机间隔，探点时刻逐次错开且无定频时钟
                return False
            return True
        if at_point and remaining <= 0.:
            self.expired_at = now if self.expired_at is None else self.expired_at
            self.absent_waited += dt
            if self.absent_waited >= self._absent_wait_s:
                self.missed += 0 if not self.seen_buff else 1
                self._event(now, 'flower_inactive', waited_s=round(self.absent_waited, 1),
                            reason='no_buff_at_start' if not self.seen_buff else 'no_refresh')
                self._pause(now)
                return False
            if self.seen_buff and now-self.expired_at >= self._max_wait_s:
                self.missed += 1
                self._event(now, 'flower_missed', waited_s=round(now-self.since, 2), reason='no_refresh')
                self.state, self.since = 'idle', now
                retry_s = self._sample_timing('retry', float(self.opts['retry_s']))
                self.retry_at = now+retry_s
                return False
        return True

    def _pause(self, now, start=None):
        """进入 / 回到 inactive：照常追怪，从 start（默认现在）起按随机探点间隔后再探一次。"""
        start = now if start is None else start
        self.state, self.since, self.retry_at, self.probing = 'inactive', now, None, False
        interval_s = self._sample_timing('probe_interval', float(self.opts['probe_interval_s']))
        self.probe_at = max(now+1., start+interval_s)

    def status(self, now):
        inactive = self.state == 'inactive' or self.probing
        return {'state': self.state, 'remaining_s': None if self.remaining is None else round(self.remaining, 1),
                'waiting_s': round(now-self.since, 1) if self.state == 'due' else None,
                'got': self.got, 'missed': self.missed, 'inactive': inactive, 'probing': self.probing,
                'probes': self.probes,
                'next_probe_s': (round(max(0., self.probe_at-now), 1)
                                 if self.state == 'inactive' and self.probe_at is not None else None)}
