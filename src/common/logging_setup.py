from __future__ import annotations

import logging
import logging.handlers
import queue
import sys
import faulthandler
import threading
from pathlib import Path

from .run_diagnostics import new_run_directory

_run_directory = None
_stdio = None
_faults = None
_retention = None
_writer = None

# 写日志只入队，由 LogWriter 线程统一写文件/控制台：磁盘写入被系统挂起（11-15 测谎结束时
# 实测卡 7.4s）或控制台被快速编辑选中时，只卡写出线程，测谎、战斗等调用方不受影响。
QUEUE_LIMIT = 20000
STOP_TIMEOUT_S = 3.


def retention_status():
    return _retention.status() if _retention is not None else None


def writer_status():
    return _writer.status() if _writer is not None else None


def log_handlers():
    """实际写出的处理器（文件、控制台）；根 logger 上只有入队处理器。"""
    return list(_writer.handlers) if _writer is not None else []


def current_run_directory(runtime):
    if _run_directory is not None and _run_directory.parent == Path(runtime) / 'run_logs':
        return _run_directory
    return new_run_directory(runtime)


class _AsyncLogWriter:
    """有界队列 + 单独写出线程。队列满时丢弃并计数，绝不让调用线程等待。"""

    def __init__(self, handlers, limit=QUEUE_LIMIT):
        self.handlers = []
        for handler in handlers:
            self.add_handler(handler)
        self.queue = queue.Queue(maxsize=limit)
        self.dropped = 0
        self.written = 0
        self._sentinel = object()
        self._thread = threading.Thread(target=self._run, name='LogWriter', daemon=True)
        self._thread.start()

    def add_handler(self, handler, index=None):
        """处理器只归写出线程所有：从 logging.shutdown() 的清单里摘掉，由 stop() 排空后关闭。
        否则写出卡死时 shutdown 会去抢被占着的处理器锁，把进程退出拖住。"""
        refs = getattr(logging, '_handlerList', None)
        if refs is not None:
            with logging._lock:
                refs[:] = [ref for ref in refs if ref() is not handler]
        self.handlers.insert(len(self.handlers) if index is None else index, handler)

    def put(self, record):
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while True:
            record = self.queue.get()
            if record is self._sentinel:
                return
            for handler in self.handlers:
                if record.levelno >= handler.level:
                    try:
                        handler.handle(record)
                    except Exception:
                        pass
            self.written += 1

    def status(self):
        return {'queued': self.queue.qsize(), 'dropped': self.dropped, 'written': self.written,
                'alive': self._thread.is_alive()}

    def stop(self, timeout=STOP_TIMEOUT_S):
        """写完已排队的记录再停；写出线程卡死时最多等 timeout 秒，避免退出被拖住。"""
        if self._thread.is_alive():
            try:
                self.queue.put(self._sentinel, timeout=timeout)
            except queue.Full:
                return False
            self._thread.join(timeout)
        stopped = not self._thread.is_alive()
        if stopped:
            for handler in self.handlers:
                try:
                    handler.close()
                except Exception:
                    pass
        return stopped


class _EnqueueHandler(logging.handlers.QueueHandler):
    """根 logger 上唯一的写出入口；prepare 在调用线程格式化好消息与异常栈。"""

    def __init__(self, writer):
        super().__init__(writer.queue)
        self.writer = writer

    def enqueue(self, record):
        self.writer.put(record)

    def close(self):
        # logging.shutdown() 按创建逆序关闭处理器，本处理器先于文件处理器关闭：在此排空队列
        self.writer.stop()
        super().close()


class _StdioRecord(logging.LogRecord):
    """print 输出：原样写入 stdio.log 与原始 stdout/stderr。"""


class _OnlyStdio(logging.Filter):
    def filter(self, record):
        return isinstance(record, _StdioRecord)


class _NoStdio(logging.Filter):
    def filter(self, record):
        return not isinstance(record, _StdioRecord)


class _RawStream(logging.Handler):
    def __init__(self, stream, name):
        super().__init__()
        self.stream, self.stream_name = stream, name
        self.addFilter(self._match)

    def _match(self, record):
        return getattr(record, 'stdio_stream', None) == self.stream_name

    def emit(self, record):
        try:
            self.stream.write(record.msg)
            self.stream.flush()
        except Exception:
            pass


class _Tee:
    def __init__(self, original, name, writer):
        self.original, self.name, self.writer = original, name, writer

    def write(self, text):
        if text:
            record = _StdioRecord('stdio', logging.INFO, '', 0, text, (), None)
            record.stdio_stream = self.name
            self.writer.put(record)
        return len(text)

    def flush(self):
        # 写出线程每条都会 flush；这里等待会重新引入阻塞
        pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return 'utf-8'


def _stop_writer():
    global _writer
    if _writer is not None:
        _writer.stop()
        _writer = None


def shutdown_logging():
    global _run_directory, _stdio, _faults, _retention
    if _retention is not None:
        _retention.close()
        _retention = None
    for name in ('stdout', 'stderr'):
        value = getattr(sys, name)
        if isinstance(value, _Tee):
            setattr(sys, name, value.original)
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if isinstance(handler, _EnqueueHandler):
            root.removeHandler(handler)
            logging.Handler.close(handler)
    _stop_writer()
    if _faults is not None:
        faulthandler.disable()
        _faults.close()
        _faults = None
        sys.excepthook = sys.__excepthook__
        threading.excepthook = threading.__excepthook__
        logging.captureWarnings(False)
    _run_directory = _stdio = None


def setup_logging(runtime: Path, level: int = logging.INFO, *, config=None) -> None:
    global _run_directory, _stdio, _faults, _retention, _writer
    shutdown_logging()
    root = logging.getLogger()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    _run_directory = new_run_directory(runtime)
    log_dir = runtime / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "console.log", maxBytes=20 * 2**20, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.setLevel(level)
    archive = logging.handlers.RotatingFileHandler(
        _run_directory / 'console.log', maxBytes=16 * 2**20, backupCount=3, encoding='utf-8')
    archive.setFormatter(fmt)
    handlers = [file_handler, archive]
    if sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(fmt)
        handlers.append(stream)
    for handler in handlers:
        handler.addFilter(_NoStdio())
    _stdio = logging.handlers.RotatingFileHandler(
        _run_directory / 'stdio.log', maxBytes=16 * 2**20, backupCount=3, encoding='utf-8', delay=True)
    _stdio.terminator = ''
    _stdio.setFormatter(logging.Formatter('%(message)s'))
    _stdio.addFilter(_OnlyStdio())
    handlers.append(_stdio)
    for name in ('stdout', 'stderr'):
        original = getattr(sys, name)
        if original is not None:
            handlers.append(_RawStream(original, name))
    _writer = _AsyncLogWriter(handlers)
    root.addHandler(_EnqueueHandler(_writer))
    sys.stdout = _Tee(sys.stdout, 'stdout', _writer)
    sys.stderr = _Tee(sys.stderr, 'stderr', _writer)
    _faults = (_run_directory / 'faults.log').open('a', encoding='utf-8')
    faulthandler.enable(file=_faults, all_threads=True)
    sys.excepthook = lambda kind, value, tb: root.critical(
        '未捕获的主线程异常', exc_info=(kind, value, tb))
    threading.excepthook = lambda args: root.critical(
        '未捕获的线程异常：%s', args.thread.name if args.thread else '?',
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    logging.captureWarnings(True)
    from .log_retention import LogRetention
    _retention = LogRetention.from_config(runtime, config, active_directory=_run_directory)
    _retention.start()
    root.info('本次运行日志：%s', _run_directory)
