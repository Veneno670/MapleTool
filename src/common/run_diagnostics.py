"""Per-run evidence, managed by the dedicated log retention budget.

Producers only enqueue small JSON-compatible observations (never image arrays).
The bounded queue protects recognition latency; any loss is explicitly counted.
Per-frame streams are rate-limited by ``due()`` before the row is even built;
rows whose recognition state changed are always kept.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import platform
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


def new_run_directory(runtime):
    path = Path(runtime) / 'run_logs' / f'{datetime.now():%Y%m%d-%H%M%S-%f}-p{os.getpid()}'
    path.mkdir(parents=True, exist_ok=False)
    return path


def _redact(value):
    if isinstance(value, dict):
        return {str(k): ('<redacted>' if any(s in str(k).lower() for s in
                ('password', 'secret', 'token', 'api_key', 'device_key', 'bark')) else _redact(v))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


def run_metadata(core):
    import cv2
    from src.common.config import ROOT
    hashes = {}
    # Hash current working-tree code, including uncommitted recognizer changes.
    for base in (ROOT / 'src',):
        for path in sorted(base.rglob('*.py')):
            hashes[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    character = core.cfg.get('character', {})
    template_dir = ROOT / (character.get('template_dir') or
                          ('data/templates/players/' + character['name'] if character.get('name')
                           else 'data/templates/player'))
    assets = {}
    if template_dir.is_dir():
        for path in sorted(template_dir.rglob('*')):
            if path.is_file():
                assets[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'schema_version': 1, 'started_at': datetime.now().astimezone().isoformat(),
            'wall_time': time.time(), 'monotonic': time.perf_counter(),
            'python': platform.python_version(), 'platform': platform.platform(),
            'opencv_version': cv2.__version__, 'opencv_threads': cv2.getNumThreads(),
            'recognizers': core.localization_summary(), 'config': _redact(core.cfg),
            'source_sha256': hashes, 'character_template_sha256': assets}


class RunDiagnostics:
    def __init__(self, directory, metadata, *, heartbeat=None, queue_size=8192,
                 segment_bytes=64 * 2**20, storage_status=None,
                 frame_sample_hz=0., detail_sample_hz=0.):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / 'manifest.json').write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
        self.queue = queue.Queue(maxsize=queue_size)
        self.heartbeat = heartbeat
        self.storage_status = storage_status
        self.segment_bytes = segment_bytes
        self.frame_period = 1. / frame_sample_hz if frame_sample_hz > 0 else 0.
        self.detail_period = 1. / detail_sample_hz if detail_sample_hz > 0 else 0.
        self._samples = {}
        self.sampled_out = 0
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self.accepted = self.written = self.dropped = self.write_errors = 0
        self.storage_dropped = 0
        self.last_error = ''
        self._part = 0
        self._stream = None
        self._bytes = 0
        self._thread = threading.Thread(target=self._run, name='RunDiagnostics', daemon=True)
        self._thread.start()

    def due(self, stream, key=None, *, detail=False):
        """限频采样：距该流上次记录满一个周期，或 key（识别状态）变化时返回 True。

        每个 stream 只由一个生产线程调用，无需加锁；周期为 0 时每次都记录。
        """
        period = self.detail_period if detail else self.frame_period
        now = time.perf_counter()
        last = self._samples.get(stream)
        if last is not None and now - last[0] < period and key == last[1]:
            if not detail:
                self.sampled_out += 1
            return False
        self._samples[stream] = (now, key)
        return True

    def offer(self, kind, data):
        with self._lock:
            if self._closing.is_set():
                return False
            try:
                item = {'kind': kind, 'wall_time': time.time(), 'monotonic': time.perf_counter(),
                        'data': copy.deepcopy(data)}
            except Exception as exc:
                self.dropped += 1
                self._error(exc)
                return False
            try:
                self.queue.put_nowait(item)
            except queue.Full:
                self.dropped += 1
                if self.dropped == 1:
                    log.error('运行记录队列已满，开始丢失记录；查看 diagnostics.dropped')
                return False
            self.accepted += 1
            return True

    def status(self):
        return {'directory': str(self.directory), 'accepted': self.accepted,
                'written': self.written, 'dropped': self.dropped,
                'write_errors': self.write_errors, 'last_error': self.last_error,
                'storage_dropped': self.storage_dropped, 'sampled_out': self.sampled_out,
                'queued': self.queue.qsize(), 'writer_alive': self._thread.is_alive()}

    def _write(self, row):
        try:
            if row['kind'] not in ('health', 'run_end', 'event') and self.storage_status is not None:
                storage = self.storage_status() or {}
                if storage.get('pressure'):
                    self.storage_dropped += 1
                    self.dropped += 1
                    return False
            payload = (json.dumps(row, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                       + '\n').encode('utf-8')
            if len(payload) > max(self.segment_bytes, 2**20):
                raise ValueError('单条运行日志过大，拒绝写入')
            if self._stream is None or self._bytes + len(payload) > self.segment_bytes:
                if self._stream is not None:
                    self._stream.close()
                self._stream = None
                self._part += 1
                self._stream = (self.directory / f'records-{self._part:06d}.jsonl').open('xb')
                self._bytes = 0
            self._stream.write(payload)
            self._bytes += len(payload)
            return True
        except Exception as exc:
            self._error(exc)
            return False

    def _error(self, exc):
        self.write_errors += 1
        self.last_error = str(exc)
        if self.write_errors == 1 or self.write_errors % 1000 == 0:
            log.exception('运行证据写入失败：%s', self.directory)

    def _flush(self):
        try:
            if self._stream is not None:
                self._stream.flush()
        except Exception as exc:
            self._error(exc)

    def _run(self):
        next_heartbeat = next_flush = 0.
        try:
            while not self._closing.is_set() or not self.queue.empty():
                now = time.perf_counter()
                if now >= next_heartbeat and not self._closing.is_set():
                    next_heartbeat = now + 5.
                    try:
                        data = self.heartbeat() if self.heartbeat else {}
                        self._write({'kind': 'health', 'wall_time': time.time(), 'monotonic': now,
                                     'data': {**data, 'recorder': self.status()}})
                    except Exception as exc:
                        self._error(exc)
                try:
                    row = self.queue.get(timeout=.2)
                except queue.Empty:
                    row = None
                if row is not None:
                    if self._write(row):
                        self.written += 1
                    self.queue.task_done()
                if now >= next_flush:
                    self._flush()
                    next_flush = now + 1.
            self._write({'kind': 'run_end', 'wall_time': time.time(),
                         'monotonic': time.perf_counter(), 'data': self.status()})
            self._flush()
        finally:
            if self._stream is not None:
                try:
                    self._stream.close()
                except Exception as exc:
                    self._error(exc)

    def close(self):
        with self._lock:
            self._closing.set()
        self._thread.join(timeout=10.)
        if self._thread.is_alive():
            self.last_error = '运行记录关闭超时，队列可能未写完'
            log.error(self.last_error)
