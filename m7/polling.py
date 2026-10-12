"""单请求后台采样，不在 GUI 线程读取后端。"""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, QTimer, Signal


class SnapshotPoller(QObject):
    updated = Signal(object)
    failed = Signal(str)
    events = Signal(object)

    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.closed = False
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="M7Snapshot")
        self._future = None
        self._generation = 0
        self._sample_generation = 0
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
            self._future = self._pool.submit(self._sample)

    def invalidate(self):
        """操作发生后丢弃此前采样的状态，保留其已消费的事件。"""
        self._generation += 1

    def _sample(self):
        return self.backend.snapshot(), self.backend.drain_events(100)

    def collect(self):
        if self.closed or self._future is None or not self._future.done():
            return
        future, self._future = self._future, None
        try:
            value, events = future.result()
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            if self._sample_generation == self._generation:
                self.updated.emit(value)
            if events:
                self.events.emit(events)

    def close(self):
        self.closed = True
        self.timer.stop()
        self.collect_timer.stop()
        self._pool.shutdown(wait=True, cancel_futures=True)
