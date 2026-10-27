from __future__ import annotations

import logging
import logging.handlers
import sys
import faulthandler
import threading
from pathlib import Path

from .run_diagnostics import new_run_directory

_run_directory = None
_stdio = None
_faults = None
_retention = None


def retention_status():
    return _retention.status() if _retention is not None else None


def current_run_directory(runtime):
    if _run_directory is not None and _run_directory.parent == Path(runtime) / 'run_logs':
        return _run_directory
    return new_run_directory(runtime)


class _Tee:
    def __init__(self, original, archive, lock):
        self.original, self.archive, self.lock = original, archive, lock

    def write(self, text):
        if text:
            with self.lock:
                self.archive.emit(logging.LogRecord('stdio', logging.INFO, '', 0, text, (), None))
        if self.original is not None:
            self.original.write(text)
        return len(text)

    def flush(self):
        with self.lock:
            self.archive.flush()
        if self.original is not None:
            self.original.flush()

    def isatty(self):
        return False

    @property
    def encoding(self):
        return 'utf-8'


def setup_logging(runtime: Path, level: int = logging.INFO, *, config=None) -> None:
    global _run_directory, _stdio, _faults, _retention
    if _retention is not None:
        _retention.close()
    for name in ('stdout', 'stderr'):
        value = getattr(sys, name)
        if isinstance(value, _Tee):
            setattr(sys, name, value.original)
    if _stdio is not None:
        _stdio.close()
    if _faults is not None:
        faulthandler.disable()
        _faults.close()
    _run_directory = new_run_directory(runtime)
    log_dir = runtime / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "console.log", maxBytes=20 * 2**20, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(level)
    archive = logging.handlers.RotatingFileHandler(
        _run_directory / 'console.log', maxBytes=16 * 2**20, backupCount=3, encoding='utf-8')
    archive.setFormatter(fmt)
    handlers = [file_handler, archive]
    if sys.stderr is not None:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        handlers.append(stream)
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    root.handlers[:] = handlers
    _stdio = logging.handlers.RotatingFileHandler(
        _run_directory / 'stdio.log', maxBytes=16 * 2**20, backupCount=3, encoding='utf-8')
    _stdio.terminator = ''
    _stdio.setFormatter(logging.Formatter('%(message)s'))
    lock = threading.RLock()
    sys.stdout = _Tee(sys.stdout, _stdio, lock)
    sys.stderr = _Tee(sys.stderr, _stdio, lock)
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
