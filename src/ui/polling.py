"""单请求后台采样，不在 GUI 线程读取后端。"""
from concurrent.futures import ThreadPoolExecutor
import time
from PySide6.QtCore import QObject, QTimer, Signal, Qt


class SnapshotPoller(QObject):
    updated = Signal(object)
    failed = Signal(str)
    events = Signal(object)

    def __init__(self, backend, timeout_s=3, clock=time.monotonic, *, daemon=False):
        super().__init__()
        self.backend = backend
        self.daemon=daemon
        self.closed = False
        from src.ui.background import DaemonExecutor
        self._pool = (DaemonExecutor if daemon else ThreadPoolExecutor)(max_workers=1, thread_name_prefix="M7Snapshot")
        self._future = None
        self._generation = 0
        self._sample_generation = 0
        self._drop_events_before = 0
        self._clock, self.timeout_s = clock, timeout_s
        self._submitted = 0.
        self._timed_out = False
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.request)
        self.collect_timer = QTimer(self)
        self.collect_timer.setInterval(40)
        self.collect_timer.timeout.connect(self.collect)

    def start(self):
        self.timer.start()
        self.collect_timer.start()
        self.request()

    def request(self):
        if self.closed:
            return
        self.collect()
        if self._future is None:
            self._sample_generation = self._generation
            self._submitted = self._clock()
            self._timed_out = False
            self._future = self._pool.submit(self._sample)

    def invalidate(self, drop_events=False):
        """操作发生后丢弃此前采样的状态，保留其已消费的事件。"""
        self._generation += 1
        if drop_events:
            self._drop_events_before = self._generation

    def _sample(self):
        return self.backend.snapshot(), self.backend.drain_events(100)

    def collect(self):
        if self.closed or self._future is None:
            return
        if not self._future.done():
            if not self._timed_out and self._clock() - self._submitted >= self.timeout_s:
                self._timed_out = True
                self.invalidate()
                cancel = getattr(self.backend, "cancel_sample", None)
                if cancel:
                    cancel()
                self.failed.emit("状态采样超时；旧数据已失效")
            return
        future, self._future = self._future, None
        try:
            value, events = future.result()
        except Exception as exc:
            if self._sample_generation == self._generation:
                self.failed.emit(str(exc))
        else:
            if self._sample_generation == self._generation:
                self.updated.emit(value)
            if events and self._sample_generation >= self._drop_events_before:
                self.events.emit(events)

    def close(self):
        self.closed = True
        self.timer.stop()
        self.collect_timer.stop()
        cancel = getattr(self.backend, "cancel_sample", None)
        if cancel:
            cancel()
        self._pool.shutdown(wait=not self.daemon, cancel_futures=True)


class FramePoller(SnapshotPoller):
    """Separate worker and generation: no status reads, events, or shared cancellation."""
    def __init__(self, read_frame, fps=15):
        from types import SimpleNamespace
        # 预览只用于看画面，不影响识别和控制；10-31 默认降到 15 省 CPU
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 1 <= fps <= 60:
            raise ValueError(f'预览帧率须为 1~60，当前为 {fps!r}')
        super().__init__(SimpleNamespace(snapshot=read_frame, drain_events=lambda limit: []),
                         timeout_s=.5, daemon=True)
        self.active = False
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(round(1000 / fps))
        self.collect_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.collect_timer.setInterval(5)

    def request(self):
        if self.active:
            super().request()

    def resume(self):
        if self.closed or self.active:
            return
        self.active = True
        self.start()

    def pause(self):
        if self.active:
            self.active = False
            self.invalidate()
            self.timer.stop()
            self.collect_timer.stop()
