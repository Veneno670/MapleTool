"""出手判定用的位置误差（攻击判定框每边内缩多少屏幕像素）。

人物识别在看不见人物时给出的 error_screen 是“下一帧到多大范围里找人物”的 3σ，随看不见的时间
增长（11-13 实测 21px → 125px 以上）；而推算位置的实际偏差并不随时间增长（2 秒内 p90 约 11~15px）。
拿它直接缩攻击框，看不见越久框越小，约 17% 的这类帧里怪在完整攻击框内却被判打不到。

这里按实测偏差分档给出手专用的缩量；人物识别自己的 error_screen 不变（他人排除半径、画面误差框照旧）。
实测（run 20261113-004553，横向 px，推算位置 vs 重新看见的位置）：
- 停稳超过 1 秒才看不见：中位 0、p90 约 7；
- 刚停下不到 1 秒就看不见：松键后人物还会滑一小段、镜头还在跟，偏差 5~10，方向随时间反转；
- 看不见期间还在移动或小地图位置在变（被撞退、落地）：p90 约 16；
- 纵向 p99 2.8。
只缩不放：任何一档都不超过人物识别给出的原始误差。
"""
from __future__ import annotations

MOVE_KEYS = frozenset(('left', 'right', 'up', 'down', 'jump', 'teleport'))

DEFAULTS = {
    'enabled': True,
    'settled_px': 6.,        # 停稳超过 settle_s 后才看不见
    'just_stopped_px': 10.,  # 停下不到 settle_s 就看不见
    'moving_px': 20.,        # 最近 settle_s 内按过移动键或小地图位置变过
    'long_lost_px': 20.,     # 看不见超过 long_lost_s（样本少，保守）
    'vertical_px': 4.,
    'settle_s': 1.0,
    'long_lost_s': 2.0,
    'pose_change_px': 1.0,   # 小地图位置变化超过这么多世界像素才算“在动”
}


class AttackInset:
    def __init__(self, cfg=None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self._last_motion = None     # 最近一次按着移动键或小地图位置变化的时刻
        self._pose = None
        self.last = (None, 'none')   # 最近一帧的 (缩量, 档位)，供日志

    def reset(self):
        self._last_motion = None
        self._pose = None

    def observe(self, ts, keys, pose):
        """每帧调用（包括只跟踪的帧）：记录最近一次“在动”的时刻。"""
        moving = bool(MOVE_KEYS & set(keys or ()))
        x, y = getattr(pose, 'x', None), getattr(pose, 'feet_y', None)
        if getattr(pose, 'ok', False) and x is not None and y is not None:
            if self._pose is not None and (abs(x - self._pose[0]) > float(self.cfg['pose_change_px'])
                                           or abs(y - self._pose[1]) > float(self.cfg['pose_change_px'])):
                moving = True
            if self._pose is None or moving:
                self._pose = (x, y)
        if moving:
            self._last_motion = ts

    def error(self, self_obs, ts):
        """返回 (出手用的 error_screen 或 None, 档位名)。"""
        self.last = self._error(self_obs, ts)
        return self.last

    def _error(self, self_obs, ts):
        if self_obs.position == 'unusable':
            return None, 'unusable'
        if self_obs.position == 'visual' and self_obs.evidence == 'strong':
            return None, 'strong'
        raw = self_obs.error_screen
        if self_obs.position == 'visual' or not self.cfg.get('enabled', True) or raw is None:
            return raw, 'weak' if self_obs.position == 'visual' else 'raw'
        cfg = self.cfg
        settle = float(cfg['settle_s'])
        since_motion = None if self._last_motion is None else ts - self._last_motion
        lost_at = self_obs.last_seen_ts
        if since_motion is not None and since_motion < settle:
            name = 'moving'
        elif lost_at is not None and ts - lost_at > float(cfg['long_lost_s']):
            name = 'long_lost'
        elif self._last_motion is not None and lost_at is not None and lost_at - self._last_motion < settle:
            name = 'just_stopped'
        else:
            name = 'settled'
        horizontal = float(cfg[f'{name}_px'])
        return (min(float(raw[0]), horizontal), min(float(raw[1]), float(cfg['vertical_px']))), name
