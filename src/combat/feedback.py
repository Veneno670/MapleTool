"""只读受击反馈；按键成功不能当作命中，重复帧或稀疏观测不能算漏击。"""
from src.common.skills import selected_skill
from collections import deque
import math

from src.combat.targeting import live_mobs


class HitFeedback:
    def __init__(self, cfg):
        self.cfg = cfg
        self.window = cfg['combat']['hit_feedback_s']
        self.history = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.pending = deque()
        self.misses = {}
        self._last_ts = None

    def cast(self, track_ids, timestamp):
        ids = tuple(dict.fromkeys(track_ids))[:int(selected_skill(self.cfg)['mob_count'])]
        self.pending.append((timestamp, ids))

    def observe(self, perception, now):
        ts = perception.get('timestamp')
        if (not isinstance(ts, (int, float)) or not math.isfinite(ts)
                or not 0 <= now-ts <= self.cfg['perception']['stale_s']
                or perception.get('stale') or perception.get('error')):
            return
        alive = {m['track_id'] for m in live_mobs(perception)}
        hits = {m.get('track_id') for m in perception.get('mobs', [])
                if str(m.get('action', '')).startswith(('hit', 'die'))}
        if self._last_ts is None or ts > self._last_ts:
            self.history.append((ts, alive, hits))
            self._last_ts = ts
        self.misses = {tid: n for tid, n in self.misses.items() if tid in alive and tid not in hits}
        while self.pending and now-self.pending[0][0] >= self.window:
            start, ids = self.pending.popleft()
            samples = [h for h in self.history if start <= h[0] <= start+self.window]
            for tid in ids:
                if any(tid in h[2] for h in samples):
                    self.misses.pop(tid, None)
                elif (tid in alive and tid not in hits and sum(tid in h[1] for h in samples)
                      >= self.cfg['combat']['hit_feedback_min_frames']):
                    self.misses[tid] = self.misses.get(tid, 0)+1
                else:
                    # 观测不足会打断连续漏击，不能把未知结果累计为失败。
                    self.misses.pop(tid, None)
        cutoff = now-self.window-2/self.cfg['combat']['fps']
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()
