"""Bounded asynchronous JSONL writer; never performs file IO in submit()."""
from copy import deepcopy
import json
import logging
from queue import Queue, Empty, Full
import threading

log = logging.getLogger(__name__)


class AsyncEventLog:
    def __init__(self, capacity=4096, max_bytes=64 * 2**20):
        self._queue = Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._thread = None
        self._base = self._path = None
        self._part = 0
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

    def _write(self, base, event):
        if self._base != base:
            self._base, self._path, self._part = base, base, 0
        if self._path.exists() and self._path.stat().st_size >= self.max_bytes:
            self._part += 1
            self._path = base.with_name(f'{base.stem}-part{self._part:06d}{base.suffix}')
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event, ensure_ascii=False)+'\n')

    def _run(self):
        while not self._closed.is_set() or not self._queue.empty():
            try:
                path, event = self._queue.get(timeout=.05)
            except Empty:
                continue
            try:
                self._write(path, event)
            except Exception:
                self.errors += 1
                # Persistent disk failures must not flood the console log.
                if self.errors & (self.errors - 1) == 0:
                    log.exception('战斗事件后台写入失败（累计 %d 次）', self.errors)
            finally:
                self._queue.task_done()

    def close(self, timeout=1.):
        with self._lock:
            self._closed.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return thread is None or not thread.is_alive()
