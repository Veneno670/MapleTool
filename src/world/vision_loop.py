"""视觉主线程：取最新帧做小地图定位，定位失败时识别实际所在地图（从 core.py 拆出，11-27）。"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("src.core")


class VisionLoop(threading.Thread):
    """视觉主线程（D10：30 FPS）：取最新帧 → 小地图定位。结果放在 localizer.latest 供各处读取。"""

    def __init__(self, core, fps: float):
        super().__init__(daemon=True, name="VisionLoop")
        self.core = core
        self.period = 1.0 / fps
        self._slow_period = None          # 测谎期间降频后的周期；None = 正常频率
        self._halt = threading.Event()
        self._wake = threading.Event()    # 退出测谎或停止时立即叫醒
        self.fps = 0.0
        self.identify_period = float(core.cfg.get("minimap", {}).get("identify_period_s", 1.0))

    @property
    def throttled(self) -> bool:
        return self._slow_period is not None

    def set_lie_detector(self, active: bool, fps: float = 0.) -> None:
        """测谎期间人物无敌、按键已松开，位置不变：小地图定位降到 fps 次/秒（0 = 不降）。
        要比人物识别的降频高，免得感知拿到超过 0.25s 的定位而清空人物跟踪。退出后立即叫醒。"""
        slow = 1.0 / float(fps) if active and fps and float(fps) > 0 else None
        if slow is not None:
            slow = max(slow, self.period)
        if slow != self._slow_period:
            self._slow_period = slow
            log.info('小地图定位%s', f'降到 {1 / slow:g} 次/秒（测谎）' if slow else '恢复原频率')
        if not active:
            self._wake.set()

    def run(self) -> None:
        last_id, count, t0 = None, 0, time.perf_counter()
        identify_at = 0.0
        while not self._halt.is_set():
            self._wake.clear()     # 先清再处理：处理期间来的叫醒不会丢
            t_next = time.perf_counter() + (self._slow_period or self.period)
            loc = self.core.localizer
            pkt = self.core.capture.get_frame()
            if pkt is not None and (pkt.backend, pkt.frame_id) != last_id:
                last_id = (pkt.backend, pkt.frame_id)
                pose = None
                if loc is not None:
                    try:
                        locate_started=time.perf_counter()
                        pose = loc.update(pkt.image, pkt.timestamp)
                        localization_ms = (time.perf_counter()-locate_started)*1000
                        self.core.timings.add('localization', localization_ms)
                        combat = self.core.combat
                        context = combat.tracking_context()
                        diagnostics = getattr(self.core, 'run_diagnostics', None)
                        if diagnostics is not None and diagnostics.due(
                                'localization', (pose.ok, pose.reason, pose.platform_id, pose.rope_id)):
                            diagnostics.offer('localization', {
                                'frame_id': pkt.frame_id, 'timestamp': pkt.timestamp,
                                'capture_backend': pkt.backend, 'shape': list(pkt.image.shape),
                                'map_id': self.core.cfg.get('bot', {}).get('map_id'),
                                'processing_ms': localization_ms,
                                'age_s': max(0., time.perf_counter()-pkt.timestamp),
                                'pose': pose.brief(), 'keys': sorted(self.core.driver.active),
                                'context': context.brief()})
                        self.core.observations.publish(
                            pkt, pose, self.core.driver.active, self.core.driver.facing, context)
                    except Exception:
                        log.exception("localization failed")
                # 小地图与当前地图对不上（换图/配置地图不符）时，约每秒识别一次实际所在地图
                now = time.perf_counter()
                if (pose is None or not pose.ok) and now >= identify_at:
                    identify_at = now + self.identify_period
                    try:
                        self.core._maybe_switch_map(pkt.image)
                    except Exception:
                        log.exception("map identification failed")
                count += 1
            now = time.perf_counter()
            if now - t0 >= 1.0:
                self.fps, count, t0 = count / (now - t0), 0, now
            self._wake.wait(max(0.0, t_next - time.perf_counter()))

    def stop(self) -> None:
        self._halt.set()
        self._wake.set()
        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout=2.)
