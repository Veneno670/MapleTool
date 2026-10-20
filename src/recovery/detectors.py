"""从每拍输入产生脱困线索（06B §4）。

只检测“持续”成立的异常：单帧没识别、一次动作没成功都只是现象，不是线索。
人物识别的 ``position == 'unusable'`` 不是线索——定点时看不到自己由人物识别自己处理
（攻击自然暂停、不移动），巡逻时移动本身就会带来重新露出的机会。
"""

from __future__ import annotations

from src.recovery.contract import Clue, RecoveryInputs


class Detectors:
    def __init__(self, params):
        self.p = params
        self.reset()

    def reset(self):
        self._stale_since = self._lost_since = self._rope_since = None

    def observe(self, inputs: RecoveryInputs, *, suppressed: bool = False) -> list[Clue]:
        """返回本拍成立的线索；``suppressed``（本模块自己的动作执行中）时只更新计时、不报线索。"""
        p, now = self.p, inputs.now
        out = []
        if inputs.frame_fresh:
            self._stale_since = None
        elif self._stale_since is None:
            self._stale_since = now
        if inputs.nav_pose is not None:
            self._lost_since = None
        elif self._lost_since is None:
            self._lost_since = now
        rope = inputs.nav_pose.get('rope') if inputs.nav_pose is not None else None
        if rope is None or inputs.climbing_expected:
            self._rope_since = None
        elif self._rope_since is None:
            self._rope_since = now
        if suppressed:
            return out
        if self._stale_since is not None and now-self._stale_since >= p.frame_stale_s:
            out.append(Clue('frame_stale', self._stale_since, {'since_s': round(now-self._stale_since, 2)}))
        if self._lost_since is not None and now-self._lost_since >= p.pose_lost_s:
            out.append(Clue('pose_lost', self._lost_since, {'since_s': round(now-self._lost_since, 2)}))
        if self._rope_since is not None and now-self._rope_since >= p.unexpected_rope_s:
            out.append(Clue('unexpected_rope', self._rope_since, {'rope_id': rope}))
        # 只在移动时判无进展：定点守点、施法、等刷怪都不算
        if inputs.moving_action and now-inputs.progress_ts >= p.no_progress_s:
            out.append(Clue('no_progress', inputs.progress_ts,
                            {'stalled_s': round(now-inputs.progress_ts, 2),
                             'goal': list(inputs.goal) if inputs.goal else None}))
        return out
