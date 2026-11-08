"""刷怪节拍估算（11-09 清残怪）：按新出现的怪轨迹推算下一轮刷新时刻。

200010111 实测每 7.03s 刷一轮（11-09 ESP32 那段 377 轮）。一只怪活过刷新时刻，它的刷新点这一轮就不补怪；
P18～P20 每轮刷新前平均还剩 0.28 只，其中约一半站在追怪范围内却没进过技能框（多半在等它自己走过来、
方向承诺或两次追击的间隔里）。所以快到刷新时放宽这些等待，赶在刷新前把够得着的残怪打掉。

一轮的判定：cluster_s 内出现至少 min_births 条新轨迹（first_seen 离现在不到 birth_age_s），且离上一轮开始
至少 min_gap 个周期——轨迹断了重新起号也会产生「新轨迹」，单只或离上一轮太近的不算。
11-09 用两段 44 分钟记录回放标定：min_births=2、min_gap=0.85 认出 99% 的刷新，清残怪窗口约 93% 落在真实刷新前 2 秒内。
"""
from __future__ import annotations

import math


class WaveClock:
    def __init__(self, period_s: float = 7.0, *, cluster_s: float = 1.5, min_births: int = 2,
                 birth_age_s: float = 0.4, min_gap: float = 0.85, learn: float = 0.2):
        self.period = float(period_s)
        self.cluster_s, self.min_births, self.birth_age_s = float(cluster_s), int(min_births), float(birth_age_s)
        self.min_gap, self.learn = float(min_gap), float(learn)
        self.last_start: float | None = None
        self.waves = 0
        self._seen: set = set()
        self._pending: list[float] = []      # 还没凑够一批的新轨迹出现时刻

    def observe(self, mobs, now: float) -> bool:
        """每拍喂入当前识别到的怪（dict，含 track_id、first_seen）；认出新一轮时返回 True。"""
        for m in mobs or ():
            tid, first = m.get('track_id'), m.get('first_seen')
            if tid is None or tid in self._seen:
                continue
            self._seen.add(tid)
            if first is not None and now-float(first) <= self.birth_age_s:
                self._pending.append(float(first))
        if len(self._seen) > 2000:
            self._seen = set(list(self._seen)[-500:])
        self._pending = [t for t in self._pending if now-t <= self.cluster_s]
        if len(self._pending) < self.min_births:
            return False
        start = min(self._pending)
        if self.last_start is not None and start-self.last_start < self.min_gap*self.period:
            self._pending = []
            return False
        if self.last_start is not None:
            # 中间漏看了几轮也能校准：取最接近的整数倍
            gap = start-self.last_start
            cycles = max(1, round(gap/self.period))
            measured = gap/cycles
            if abs(measured-self.period) <= .15*self.period:
                self.period += self.learn*(measured-self.period)
        self.last_start, self._pending = start, []
        self.waves += 1
        return True

    def time_to_next(self, now: float) -> float | None:
        """离下一次刷新还有多久；还没认出过一轮时为 None。"""
        if self.last_start is None:
            return None
        k = max(1, math.ceil((now-self.last_start)/self.period))
        return self.last_start+k*self.period-now

    def urgent(self, now: float, window_s: float) -> bool:
        left = self.time_to_next(now)
        return left is not None and left <= window_s
