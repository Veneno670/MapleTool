"""游戏「卡住」方向键的检测与补按（11-15 ESP32 卡键跌落）。

程序这边按键事件完整、Windows 也收到了松开，但游戏在动作切换那一帧（瞬移执行、后摇结束）吞了方向键
松开，之后一直当成按着：程序什么都没按，人物却持续朝一边走；程序按反方向，左右抵消站着不动。
游戏的按键状态只能靠再按一次那个键、再松开来重新同步。

检测只用定位：程序没按左右键已超过 quiet_s，人物在同一平台上、不在绳上，最近 window_s 里
**按走路的样子**持续朝同一方向移动：
- 三个等长小段每段都同向走了 ≥ seg_px，整段 ≥ min_px（11-15 实录卡键：约 150px/s 一直走）；
- 纵向读数不变（被怪击退会跳起一格，11-15 长测 4 次误判里 3 次 -434→-450）；
- 没有单拍大跳变（瞬移）。
被怪击退只推 0.4s 左右、60–97px 就停，过不了「三段都在走」。
"""

from __future__ import annotations

import logging
from collections import deque

log = logging.getLogger(__name__)

DIRECTIONS = ('left', 'right')


class PhantomKeyGuard:
    def __init__(self, driver, quiet_s=.35, window_s=.75, min_px=70., seg_px=15., max_step_px=40.,
                 hop_px=8., tap_s=.05, cooldown_s=2.):
        self.driver = driver
        self.quiet_s, self.window_s, self.min_px, self.seg_px = quiet_s, window_s, min_px, seg_px
        self.max_step_px, self.hop_px = max_step_px, hop_px
        self.tap_s, self.cooldown_s = tap_s, cooldown_s
        self.samples: deque = deque()
        self.last_direction_at = None     # 程序最后一次按着左/右的时刻
        self.last_resync = float('-inf')
        self.resyncs = 0

    def reset(self):
        self.samples.clear()
        self.last_direction_at = None

    def drift(self, now, x, platform_id, rope_id, y=None) -> str | None:
        """登记一拍定位（y 为纵向原始读数，用来排除击退跳起）；返回疑似被游戏卡住的方向，没有就 None。"""
        active = set(self.driver.active)
        if set(DIRECTIONS) & active:
            self.last_direction_at = now
            self.samples.clear()
            return None
        if active:
            # 按着技能/跳跃等：人物本来就在做别的动作，此时补按方向键会打断施法
            return None
        if x is None or platform_id is None or rope_id is not None:
            self.samples.clear()
            return None
        if self.samples and self.samples[-1][2] != platform_id:
            self.samples.clear()
        self.samples.append((now, float(x), platform_id, y))
        while self.samples and now - self.samples[0][0] > self.window_s:
            self.samples.popleft()
        hold = getattr(self.driver, 'movement_hold_remaining', None)
        if (self.last_direction_at is not None and now - self.last_direction_at < self.quiet_s) \
                or now - self.last_resync < self.cooldown_s or (hold is not None and hold() > 0):
            return None
        span = now - self.samples[0][0]
        if len(self.samples) < 4 or span < .9 * self.window_s:
            return None
        xs = [s[1] for s in self.samples]
        ys = [s[3] for s in self.samples if s[3] is not None]
        if ys and max(ys) - min(ys) >= self.hop_px:
            return None                                   # 跳起过：击退 / 起跳，不是走路
        steps = [b - a for a, b in zip(xs, xs[1:])]
        net = xs[-1] - xs[0]
        if abs(net) < self.min_px or any(abs(d) > self.max_step_px for d in steps):
            return None
        sign = 1 if net > 0 else -1
        if any(sign * d < -4 for d in steps):
            return None                                   # 往回走过
        # 三段都在走：击退只推一下就停，卡键是一直走
        t0 = self.samples[0][0]
        for k in range(3):
            lo, hi = t0 + span * k / 3, t0 + span * (k + 1) / 3
            part = [s[1] for s in self.samples if lo - 1e-9 <= s[0] <= hi + 1e-9]
            if len(part) < 2 or sign * (part[-1] - part[0]) < self.seg_px:
                return None
        return 'right' if sign > 0 else 'left'

    def resync(self, key, now, why='') -> None:
        """补按一下 key 再松开，让游戏重新认到这个键已松开。"""
        from src.input.humanize import hold_s
        self.last_resync = now
        self.resyncs += 1
        self.samples.clear()
        dur = hold_s(self.driver, 'resync_tap', self.tap_s)
        log.warning('疑似游戏卡住方向键 %s（%s）：补按 %.0fms 重新同步（累计 %d 次）',
                    key, why, dur * 1000, self.resyncs)
        self.driver.tap(key, dur)
