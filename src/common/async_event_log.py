"""Bounded asynchronous JSONL writer; never performs file IO in submit()."""
from copy import deepcopy
import json
import logging
from queue import Queue, Empty, Full
import threading
import time

log = logging.getLogger(__name__)


class AsyncEventLog:
    # 空闲超过此秒数关闭文件句柄，会话结束后不长期占用日志文件
    IDLE_CLOSE_S = 2.

    def __init__(self, capacity=4096, max_bytes=64 * 2**20):
        self._queue = Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._thread = None
        self._base = self._path = None
        self._part = 0
        self._stream = None
        self._bytes = 0
        self._last_write = 0.
        self.max_bytes = max_bytes
        self.dropped = self.errors = 0

    def submit(self, path, event):
        # Snapshot mutable event data before the producer can change it.
        item = (path, deepcopy(event))
        with self._lock:
            if self._closed.is_set():
                self.dropped += 1
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='CombatEventLog', daemon=True)
                self._thread.start()
            try:
                self._queue.put_nowait(item)
            except Full:
                self.dropped += 1
                return False
        return True

    def _open(self):
        self._stream = self._path.open('a', encoding='utf-8')
        self._bytes = self._stream.tell()

    def _close_stream(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def _write(self, base, event):
        # 句柄常开：每条事件不再重复打开文件、查询大小。
        if self._base != base:
            self._close_stream()
            self._base, self._path, self._part = base, base, 0
        if self._stream is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._open()
        if self._bytes >= self.max_bytes:
            self._close_stream()
            self._part += 1
            self._path = base.with_name(f'{base.stem}-part{self._part:06d}{base.suffix}')
            self._open()
        line = json.dumps(event, ensure_ascii=False)+'\n'
        self._stream.write(line)
        self._bytes += len(line.encode('utf-8'))
        self._last_write = time.monotonic()

    def _run(self):
        try:
            while not self._closed.is_set() or not self._queue.empty():
                try:
                    path, event = self._queue.get(timeout=.05)
                except Empty:
                    if self._stream is not None and time.monotonic()-self._last_write >= self.IDLE_CLOSE_S:
                        self._safely(self._close_stream)
                    continue
                try:
                    self._write(path, event)
                except Exception:
                    self._failed()
                    self._safely(self._close_stream)
                finally:
                    # 队列清空时落盘：join() 返回后文件内容即可读，崩溃最多丢一批未落盘事件
                    if self._queue.empty() and self._stream is not None:
                        self._safely(self._stream.flush)
                    self._queue.task_done()
        finally:
            self._safely(self._close_stream)

    def _failed(self):
        self.errors += 1
        # Persistent disk failures must not flood the console log.
        if self.errors & (self.errors - 1) == 0:
            log.exception('战斗事件后台写入失败（累计 %d 次）', self.errors)

    def _safely(self, operation):
        try:
            operation()
        except Exception:
            self._stream = None
            self._failed()

    def close(self, timeout=1.):
        with self._lock:
            self._closed.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return thread is None or not thread.is_alive()
