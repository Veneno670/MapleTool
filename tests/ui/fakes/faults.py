"""有界、可取消的故障注入，仅改变模拟内存状态。"""
import math
import threading
import time
from tests.ui.fakes.demo import DemoBackend


class FaultBackend(DemoBackend):
    def __init__(self, *, prepare_delay_s=0, reject_start=False, sample_delay_s=0, **kwargs):
        for delay in (prepare_delay_s, sample_delay_s):
            if type(delay) not in (int, float) or not math.isfinite(delay) or not 0 <= delay <= 10:
                raise ValueError("离线延迟须为0–10秒")
        super().__init__(**kwargs)
        self.prepare_delay_s = prepare_delay_s
        self.sample_delay_s = sample_delay_s
        self.reject_start = reject_start
        self._wake = threading.Event()
        self._sample_wake = threading.Event()

    def start_combat(self, strategy, request_id, route=None):
        with self._lock:
            if self._closed or request_id <= self._cancelled_through:
                raise RuntimeError("启动已取消")
            self._wake.clear()
        self._wake.wait(self.prepare_delay_s)
        with self._lock:
            if self._closed or request_id <= self._cancelled_through:
                raise RuntimeError("启动已取消")
            if self.reject_start:
                raise RuntimeError("离线注入：启动被拒绝")
            return super().start_combat(strategy, request_id, route)

    def cancel_start(self, request_id):
        super().cancel_start(request_id)
        self._wake.set()

    def snapshot(self):
        self._sample_wake.wait(self.sample_delay_s)
        return super().snapshot()

    def cancel_sample(self):
        self._sample_wake.set()

    def close(self):
        self._wake.set()
        self._sample_wake.set()
        super().close()
