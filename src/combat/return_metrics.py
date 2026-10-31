"""定点掉台回位度量（跌落回位重做 阶段 0）：每次离开定点平台到重新站回，汇总成一条 ``return_episode`` 事件。

只读不写决策。时间按「正在做什么」归类：动作线程的运动标注（``src/common/activity.py``）、
没有动作时的脱困阶段；每一类再分「有按键」与「站着没按键」，用来找出回位慢在哪里。
平台判定与 ``scripts/diagnostics/recovery_timeline.py`` 一致：同一平台读数持续 0.3s 才算站上。
"""

STABLE_S = .3
MAX_DT_S = 1.        # 暂停、卡顿造成的长间隔不计入（暂停时决策循环不跑）
HOLD_S = 3.          # 站回定点后再等这么久收回位动作的结果（导航还要走到定点 x，结果晚到 ~0.2s）


class ReturnMeter:
    def __init__(self, *, stable_s=STABLE_S):
        self.stable_s = float(stable_s)
        self.reset()

    def reset(self):
        self.active = None           # 本次回位的累计数据；None = 在定点平台上
        self._pending = None         # 已站回、等动作结果补全每一跳的回位记录
        self._candidate = self._candidate_since = None
        self._stable = None
        self._last_t = None

    def _stable_platform(self, platform, now):
        if platform is None:
            return self._stable
        if platform != self._candidate:
            self._candidate, self._candidate_since = platform, now
        if now-self._candidate_since >= self.stable_s:
            self._stable = platform
        return self._stable

    def update(self, now, *, anchor_platform, platform, x, keys, label, plan=None):
        """每拍调用；回位结束时返回 ``return_episode`` 事件，否则返回 None。

        ``plan(platform, x)`` 可选：返回从该位置回定点的规划耗时（秒），只在开始时算一次。"""
        dt = 0. if self._last_t is None else now-self._last_t
        self._last_t = now
        stable = self._stable_platform(platform, now)
        if self._pending is not None and (self._pending['_ready'] or now-self._pending['timestamp'] >= HOLD_S):
            return self._emit()
        episode = self.active
        if episode is None:
            if stable is not None and stable != anchor_platform:
                start = self._candidate_since
                self.active = episode = {
                    'start': start, 'from_platform': anchor_platform, 'first_platform': stable,
                    'first_x': None if x is None else round(float(x), 1), 'path': [stable],
                    'planned_s': None, 'time': {}, 'hops': [], 'clears': 0, 'clear_s': 0.,
                    'lost_s': 0.}
                if plan is not None and x is not None:
                    try:
                        estimate = plan(stable, float(x))
                    except Exception:
                        estimate = None
                    episode['planned_s'] = None if estimate is None else round(float(estimate), 2)
            return None
        if 0. < dt <= MAX_DT_S:
            bucket = episode['time'].setdefault(label or 'unknown', [0., 0.])
            bucket[0 if keys else 1] += dt
            if platform is None:
                episode['lost_s'] += dt
        if stable is not None and stable != episode['path'][-1]:
            episode['path'].append(stable)
        if stable == anchor_platform:
            self._pending = dict(self._finish(self._candidate_since, returned=True, reason='returned'), _ready=False)
        return None

    def observe_event(self, event):
        """战斗事件：动作结果里的每一跳、途中清怪。站回定点后晚到的那条动作结果补进刚结束的记录。"""
        kind = event.get('kind')
        episode = self.active
        if episode is None and self._pending is not None and kind == 'action_result':
            episode = self._pending
            episode['_ready'] = True
        if episode is None:
            return
        if kind == 'action_result':
            for step in event.get('motion_steps') or ():
                episode['hops'].append({k: step.get(k) for k in
                                        ('from', 'to', 'action', 'dir', 'ok', 'landed', 'reason', 'elapsed')})
        elif kind == 'recovery_clear_end':
            episode['clears'] += 1
            episode['clear_s'] += float(event.get('elapsed_s') or 0.)

    def finish(self, now, reason):
        """会话停止：输出还在等补全的记录；未回位的也输出一条，便于统计成功率。"""
        out = [] if self._pending is None else [self._emit()]
        if self.active is not None:
            out.append(self._finish(now, returned=False, reason=reason))
        return out

    def _emit(self):
        event, self._pending = self._pending, None
        event.pop('_ready', None)
        return event

    def _finish(self, end, *, returned, reason):
        episode, self.active = self.active, None
        time_by = {label: {'active': round(v[0], 2), 'idle': round(v[1], 2)}
                   for label, v in sorted(episode.pop('time').items(), key=lambda kv: -sum(kv[1]))}
        idle = sum(v['idle'] for v in time_by.values())
        start = episode.pop('start')
        return {'timestamp': end, 'kind': 'return_episode', 'returned': returned, 'end_reason': reason,
                'started_at': start, 'duration_s': round(end-start, 2), 'idle_s': round(idle, 2),
                **episode, 'clear_s': round(episode['clear_s'], 2), 'lost_s': round(episode['lost_s'], 2),
                'time_by': time_by}
