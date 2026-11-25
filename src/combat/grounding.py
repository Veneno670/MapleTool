"""M5 只读落地门控：平台吸附可能发生在空中，沿用 M3 的 F28 确认规则。"""
import math
import threading


class GroundMonitor:
    def __init__(self, cfg):
        self.confirm_s = cfg['motion']['land_confirm_ms']/1000
        # 11-18：定位是镜头坐标时脚底贴着平台表面才有平台，跳跃顶点不会误读，落地确认缩短
        self.visual_confirm_s = float(cfg['motion'].get('visual_land_confirm_ms', 60))/1000
        self.stale_s = min(cfg['motion']['pose_timeout'], cfg['perception']['stale_s'])
        self._lock = threading.Lock()
        self._vertical = set()
        self._key_time = float('-inf')
        self._signature = self._start = self._last_t = None

    def on_key(self, key, down, timestamp):
        if key not in ('jump', 'up', 'down'):
            return
        with self._lock:
            if down:
                self._vertical.add(key)
            else:
                self._vertical.discard(key)
            self._key_time = timestamp
            self._signature = self._start = self._last_t = None

    def update(self, pose, now):
        with self._lock:
            valid = (pose is not None and pose.ok and isinstance(pose.platform_id, int)
                     and pose.rope_id is None and not self._vertical
                     and all(isinstance(v, (int, float)) and math.isfinite(v)
                             for v in (pose.t, pose.raw_y, pose.x, pose.feet_y))
                     and 0 <= now-pose.t <= self.stale_s and pose.t >= self._key_time)
            if not valid:
                self._signature = self._start = self._last_t = None
                return False
            visual = bool(getattr(pose, 'visual', False))
            signature = (pose.platform_id, 'visual') if visual else (pose.platform_id, round(pose.raw_y))
            if (signature != self._signature or self._last_t is None
                    or not 0 <= pose.t-self._last_t <= self.stale_s):
                self._signature, self._start = signature, pose.t
            self._last_t = pose.t
            # 使用定位帧时间；同一帧被重复读取不会累计落地时长。
            return pose.t-self._start >= (self.visual_confirm_s if visual else self.confirm_s)
