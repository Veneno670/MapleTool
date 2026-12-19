"""单请求后台采样，通过完成信号事件驱动回传，消除 5ms 主线程高频空轮询。"""
from concurrent.futures import ThreadPoolExecutor
import time
from PySide6.QtCore import QObject, QTimer, Signal, Qt


class SnapshotPoller(QObject):
    updated = Signal(object)
    failed = Signal(str)
    events = Signal(object)
    _worker_done = Signal()

    def __init__(self, backend, timeout_s=3, clock=time.monotonic, *, daemon=False):
        super().__init__()
        self.backend = backend
        self.daemon = daemon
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
        self._pending_request = False
        self._worker_done.connect(self.collect, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.request)
        # 保留低频兜底超时检查器，仅防后台阻塞超时，不再 5ms 忙等
        self.collect_timer = QTimer(self)
        self.collect_timer.setInterval(250)
        self.collect_timer.timeout.connect(self._check_timeout)

    def start(self):
        self.timer.start()
        self.collect_timer.start()
        self.request()

    def _notify_done(self, _future):
        if not self.closed:
            try:
                self._worker_done.emit()
            except RuntimeError:
                pass

    def request(self):
        if self.closed:
            return
        self.collect()
        if self._future is None:
            self._pending_request = False
            self._sample_generation = self._generation
            self._submitted = self._clock()
            self._timed_out = False
            fut = self._pool.submit(self._sample)
            self._future = fut
            fut.add_done_callback(self._notify_done)
        elif self._sample_generation != self._generation:
            self._pending_request = True

    def invalidate(self, drop_events=False):
        """操作发生后丢弃此前采样的状态，保留其已消费的事件。"""
        self._generation += 1
        if drop_events:
            self._drop_events_before = self._generation

    def _sample(self):
        return self.backend.snapshot(), self.backend.drain_events(100)

    def _check_timeout(self):
        if self.closed or self._future is None:
            return
        if self._future.done():
            self.collect()
            return
        if not self._timed_out and self._clock() - self._submitted >= self.timeout_s:
            self._timed_out = True
            self.invalidate()
            cancel = getattr(self.backend, "cancel_sample", None)
            if cancel:
                cancel()
            self.failed.emit("状态采样超时；旧数据已失效")

    def collect(self):
        if self.closed or self._future is None:
            return
        if not self._future.done():
            self._check_timeout()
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
        if self._pending_request and not self.closed:
            self.request()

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
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 1 <= fps <= 60:
            raise ValueError(f'预览帧率须为 1~60，当前为 {fps!r}')
        super().__init__(SimpleNamespace(snapshot=read_frame, drain_events=lambda limit: []),
                         timeout_s=.5, daemon=True)
        self.active = False
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(round(1000 / fps))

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
            self._pending_request = False
            self.invalidate()
            self.timer.stop()
            self.collect_timer.stop()
