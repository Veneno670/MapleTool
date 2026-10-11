"""仅在主环圈边界使用的补环收益判定；不参与动态工作点调度。"""
from collections import deque
import math


def attributed_death(now, last_cast):
    return last_cast is not None and 0 <= now-last_cast <= 2.5


class SweepAdaptive:
    def __init__(self, cfg, tower_spawns, start, cold=False):
        self.cfg, self.tower_spawns = cfg, set(tower_spawns)
        self.cold, self.crowd = cold, 0
        self.laps = deque(maxlen=max(1, cfg['sweep'].get('rate_window_laps', 2)))
        self.started, self.kills = start, 0
        self.pending = []
        self.active = None
        self.last_decision = {}

    @staticmethod
    def rate(laps):
        seconds = sum(t for t, k in laps)
        return sum(k for t, k in laps)/seconds if seconds > 0 else 0.

    def main_lap(self, now, kills):
        lap = (max(0., now-self.started), max(0, kills-self.kills))
        self.laps.append(lap)
        self.started, self.kills = now, kills
        completed = []
        for event in self.pending:
            event['after_laps'].append(lap)
            if len(event['after_laps']) >= 2:
                event['after_rate'] = self.rate(event.pop('after_laps'))
                event['timestamp'] = now
                completed.append(event)
        self.pending = [e for e in self.pending if 'after_laps' in e]
        # 一圈最多完成一个补环对照窗口；已有窗口不会被新的补环覆盖。
        return completed[0] if completed else None

    def begin_tower(self, now, kills):
        self.active = dict(kind='tower_effect', before_rate=self.rate(list(self.laps)[-2:]),
                           before_laps=len(self.laps), tower_start=now, start_kills=kills)

    def end_tower(self, now, kills):
        if self.active is not None:
            event = self.active
            event.update(tower_seconds=max(0., now-event['tower_start']),
                         tower_kills=max(0, kills-event.pop('start_kills')), after_laps=[])
            self.pending.append(event)
            self.active = None
        self.started, self.kills = now, kills

    def decide(self, memory, now, tower_seconds, laps):
        cfg = self.cfg['sweep']
        ages = [memory.debt_age(s, now) for s in self.tower_spawns]
        tau = max(1e-6, self.cfg['spawn']['respawn_tau_s'])
        expected = sum(-math.expm1(-age/tau) for age in ages)
        rate = self.rate(self.laps)
        gain = expected-rate*tower_seconds
        reason = ('crowd' if self.crowd >= cfg.get('tower_crowd_trigger', 5) else
                  'age' if max(ages, default=0.) >= cfg.get('tower_max_age_s', 300.) else
                  'gain' if gain > 0 else 'main_more_profitable')
        if self.cold and laps < cfg.get('calibration_laps', 1):
            reason = 'calibration'
        self.last_decision = dict(trigger=bool(ages) and reason in ('crowd', 'age', 'gain'),
                                  reason=reason, expected=expected, main_rate=rate, gain=gain,
                                  crowd=self.crowd, max_age_s=max(ages, default=0.),
                                  T_tower=tower_seconds, tau_calibrated=self.cfg['spawn'].get('tau_calibrated', False))
        return self.last_decision

    def status(self):
        return dict(tower_decision=dict(self.last_decision), main_rate=self.rate(self.laps),
                    attributed_kills=self.kills, tau_calibrated=self.cfg['spawn'].get('tau_calibrated', False))
