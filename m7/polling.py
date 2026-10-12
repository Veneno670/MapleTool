"""单请求后台采样，不在 GUI 线程读取后端。"""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, QTimer, Signal


class SnapshotPoller(QObject):
    updated = Signal(object)
    failed = Signal(str)

    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.closed = False
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="M7Snapshot")
        self._future = None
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
            self._future = self._pool.submit(self.backend.snapshot)

    def collect(self):
        if self.closed or self._future is None or not self._future.done():
            return
        future, self._future = self._future, None
        try:
            value = future.result()
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.updated.emit(value)

    def close(self):
        self.closed = True
        self.timer.stop()
        self.collect_timer.stop()
        self._pool.shutdown(wait=True, cancel_futures=True)

