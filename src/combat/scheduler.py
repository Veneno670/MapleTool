"""收益/成本与清怪债务调度；只读记忆，不导航、不施法、不读内部时钟。"""
from collections import deque
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Decision:
    site_id: int | None
    reason: str


class SiteScheduler:
    def __init__(self, sites, cfg):
        self.sites = {s.id: s for s in sites}
        self.cfg = cfg
        self.tour = []
        self.owed = set()
        self.expected_top = []
        self.events = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.failures, self.cooldown_until = {}, {}
        self.unreachable_since = None
        self._tour_owed = set()
        self._tour_active = False
        self._arrived = None
        self._failure_pending = False
        self._last_decision = None
        self._dwell_expired = None

    def _event(self, kind, now, **fields):
        self.events.append(dict(kind=kind, timestamp=now, **fields))

    def _decision(self, site_id, reason, now):
        decision = Decision(site_id, reason)
        if decision != self._last_decision:
            self._event('site_selected', now, site_id=site_id, reason=reason)
            self._last_decision = decision
        return decision

    def on_nav_failure(self, site_id, now):
        if site_id not in self.sites:
            return
        self.failures[site_id] = self.failures.get(site_id, 0)+1
        self._failure_pending = True
        if self.failures[site_id] >= self.cfg['sched']['max_nav_failures']:
            self.cooldown_until[site_id] = now+self.cfg['sched']['failure_cooldown_s']
            self.failures[site_id] = 0
            self._event('site_failure_cooldown', now, site_id=site_id,
                        until=self.cooldown_until[site_id])
            self.tour = [i for i in self.tour if i != site_id]
        if self._arrived == site_id:
            self._arrived = None

    def on_arrived(self, site_id, now):
        if site_id in self.sites:
            self.failures[site_id] = 0
            self._arrived = site_id
            self._event('site_arrived', now, site_id=site_id)

    def on_dwell_timeout(self, site_id, now):
        if site_id not in self.sites:
            return
        self._dwell_expired = site_id
        # 60秒异常上限：未能确认的点移到巡回尾部，债务不清除。
        if self._tour_active and self.tour and self.tour[0] == site_id:
            self.tour.append(self.tour.pop(0))
        self._event('site_dwell_timeout', now, site_id=site_id,
                    tour=list(self.tour), unresolved=sorted(self.owed))

    def _cost(self, costs, pose, site):
        value = costs.predict_leg(pose.get('platform'), pose.get('x'), site.platform_id, site.anchor_x)
        return value if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0 else None

    def _end_tour(self, now):
        if self._tour_active:
            self._event('debt_tour_end', now, unresolved=sorted(self._tour_owed & self.owed))
        self.tour = []
        self._tour_owed = set()
        self._tour_active = False

    def _build_tour(self, costs, pose, eligible, now, deferred_site=None):
        left = set(self.owed)
        position = dict(pose)
        tour = []
        while left:
            candidates = []
            for sid in eligible:
                site = self.sites[sid]
                if sid in tour or not site.hittable & left:
                    continue
                cost = self._cost(costs, position, site)
                if cost is not None:
                    candidates.append((cost, -len(site.hittable & left), sid))
            if not candidates:
                break
            # 超时点本轮后置；不能先覆盖掉其它工作窗口的全部欠债而又选回自己。
            alternatives = [row for row in candidates if row[2] != deferred_site]
            if alternatives:
                candidates = alternatives
            sid = min(candidates)[2]
            site = self.sites[sid]
            tour.append(sid)
            left -= site.hittable
            position = {'platform': site.platform_id, 'x': site.anchor_x}
        if tour:
            self.tour = tour
            self._tour_owed = set(self.owed)
            self._tour_active = True
            self._event('debt_tour_start', now, owed=sorted(self.owed), tour=list(tour),
                        unreachable=sorted(left))

    def select_next(self, memory, costs, pose, current_site, now):
        settings = self.cfg['sched']
        dwell_expired = self._dwell_expired == current_site and current_site is not None
        self._dwell_expired = None
        for sid, until in list(self.cooldown_until.items()):
            if now >= until:
                del self.cooldown_until[sid]
        eligible = set(self.sites)-set(self.cooldown_until)
        reachable = {sid: self._cost(costs, pose, self.sites[sid]) for sid in eligible}
        reachable = {sid: value for sid, value in reachable.items() if value is not None}
        # 冷却是有意等待，不能把它当持续不可达的90秒证据。
        if reachable or self.cooldown_until:
            self.unreachable_since = None
        elif self.unreachable_since is None:
            self.unreachable_since = now
        if (self.unreachable_since is not None
                and now-self.unreachable_since >= settings['failure_cooldown_s']):
            return self._decision(None, 'all_sites_unreachable', now)
        self.owed = {pid for pid in memory.spawn_states
                     if memory.debt_age(pid, now) > settings['max_uncleared_s']-settings['debt_lead_s']}
        rankings = []
        for sid, cost in reachable.items():
            expected = max(0., memory.expected(sid, now+cost))
            denominator = cost+expected*settings['engage_s_per_kill']
            utility = expected/denominator if denominator > 0 else 0.
            rankings.append(dict(site_id=sid, expected=expected, predicted_s=cost, utility=utility))
        rankings.sort(key=lambda row: (-row['utility'], row['predicted_s'], row['site_id']))
        self.expected_top = rankings[:5]
        if self._tour_active:
            self._tour_owed &= self.owed
            self.tour = [sid for sid in self.tour if sid in eligible
                         and self.sites[sid].hittable & self._tour_owed]
            if (self.tour and self.tour[0] == current_site == self._arrived
                    and memory.site_clear(current_site, now)):
                # site局部清完只推进巡回，不写入任何出生点last_cleared。
                self.tour.pop(0)
            if (dwell_expired and self.tour == [current_site]
                    and any(sid != current_site and self.sites[sid].hittable & self.owed
                            for sid in reachable)):
                # 末点超时结束这轮尝试，出生债务保留；其它可达欠债点应重新获得服务。
                self._end_tour(now)
            if not self.tour:
                self._end_tour(now)
        if self.owed:
            if not self._tour_active:
                self._build_tour(costs, pose, eligible, now,
                                 deferred_site=current_site if dwell_expired else None)
                if dwell_expired and self.tour and self.tour[0] == current_site:
                    self.tour.append(self.tour.pop(0))
                    self._event('debt_tour_deferred', now, site_id=current_site, tour=list(self.tour))
            if self.tour:
                # 当前姿态暂时到不了首点时顺延，不能挡住后续可达债务点。
                for index, candidate in enumerate(self.tour):
                    if candidate in reachable:
                        if index:
                            self.tour = self.tour[index:]+self.tour[:index]
                            self._event('debt_tour_unreachable_deferred', now,
                                        deferred=self.tour[-index:], tour=list(self.tour))
                        break
                sid = self.tour[0]
                if sid in reachable:
                    return self._decision(sid, 'debt', now)
            return self._decision(current_site, 'camp', now)
        self._end_tour(now)
        if not reachable:
            return self._decision(current_site, 'camp', now)
        candidates = [row for row in rankings if row['site_id'] != current_site]
        best = candidates[0] if candidates else None
        state = memory.site_states.get(current_site)
        if state and current_site in eligible and not dwell_expired:
            # 近期真实击杀才支持持续驻守，期望值不能冒充击杀或施法。
            recent = state.last_kill is not None and 0 <= now-state.last_kill <= settings['stay_horizon_s']
            if recent:
                return self._decision(current_site, 'camp', now)
            horizon = settings['stay_horizon_s']
            stay = memory.expected(current_site, now+horizon)/horizon
            if best is None or best['utility'] <= stay*(1+settings['hysteresis']):
                return self._decision(current_site, 'camp', now)
        if best is None or best['utility'] < settings['min_utility']:
            return self._decision(current_site, 'camp', now)
        reason = 'failure' if self._failure_pending else 'utility'
        self._failure_pending = False
        return self._decision(best['site_id'], reason, now)
