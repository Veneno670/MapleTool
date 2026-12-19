"""Streaming JSONL validation with a sparse byte index for historical sessions."""
from collections import Counter
from concurrent.futures import CancelledError
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from src.common.session_review import console_lines, detector_windows, sessions_from


def check_cancel(cancel):
    if cancel and cancel.is_set():
        raise CancelledError()


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def read_json(path):
    doc = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(doc, dict):
        raise ValueError(f'{path.name} 格式无效')
    return doc


def recording_issues(end, corrupt, count, retention):
    issues = []
    if end is None:
        issues.append('缺少结束标记，运行中或已中断')
    else:
        if end.get('accepted') != count or end.get('written') != count:
            issues.append('日志条数不符')
        if any(end.get(k) for k in ('dropped', 'write_errors', 'storage_dropped', 'queued')):
            issues.append('存在丢弃或写入错误')
    if corrupt:
        issues.append(f'{corrupt} 条损坏记录')
    if retention.get('removed_files'):
        issues.append('部分日志已清理')
    return issues


def decode(line):
    try:
        row = json.loads(line)
        if (isinstance(row, dict) and isinstance(row.get('kind'), str)
                and isinstance(row.get('data'), dict) and number(row.get('wall_time'))):
            return row
    except (ValueError, OverflowError, RecursionError):
        pass
    return None


@dataclass
class Block:
    path: Path
    offset: int
    first_row: int
    size: int = 0
    low: float = math.inf
    high: float = -math.inf
    digest: bytes = b''


class Archive:
    """A snapshot of one process. Never retain raw observations or private config."""
    def __init__(self, directory, cancel=None, progress=None):
        self.path = Path(directory)
        self._snapshot = self._signature()
        meta = read_json(self.path / 'manifest.json')
        if meta.get('schema_version', 1) != 1:
            raise ValueError('运行日志版本不支持')
        hashes = meta.get('source_sha256')
        self.version = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:12] if hashes else ''
        self.started = meta.get('started_at')
        config = meta.get('config') or {}
        self.sample_hz = (config.get('diagnostics') or {}).get('frame_sample_hz')
        self._origin = None
        self._legacy_clock = False
        self.blocks = []
        self.counts = Counter()
        self.issues = []
        files = sorted(self.path.glob('records-*.jsonl'))
        total = sum(p.stat().st_size for p in files)
        lifecycle = []
        end = last = None
        corrupt = done = row_id = 0
        for path in files:
            check_cancel(cancel)
            with path.open('rb') as f:
                offset = 0
                for i, line in enumerate(f):
                    if i % 512 == 0:
                        if i:
                            block.digest = digest.digest()
                        digest = hashlib.sha256()
                        check_cancel(cancel)
                        if progress:
                            progress(min(99, done * 100 // max(total, 1)))
                        block = Block(path, offset, row_id)
                        self.blocks.append(block)
                    digest.update(line)
                    row_id += 1
                    offset += len(line)
                    done += len(line)
                    block.size += len(line)
                    row = decode(line)
                    if row is None:
                        corrupt += 1
                        continue
                    if end is not None and '结束标记后仍有记录' not in self.issues:
                        self.issues.append('结束标记后仍有记录')
                    self._normalize_time(row, indexing=True)
                    t, kind, d = row['wall_time'], row['kind'], row['data']
                    block.low, block.high = min(block.low, t), max(block.high, t)
                    last = row
                    self.counts[kind] += 1
                    if kind == 'run_end':
                        end = d
                    if kind == 'event' and d.get('kind') in ('session_start', 'session_stop',
                                                             'session_pause', 'session_resume'):
                        row['_row_id'] = row_id-1
                        lifecycle.append(row)
                if offset:
                    block.digest = digest.digest()
        if last is not None and (not lifecycle or last is not lifecycle[-1]):
            lifecycle.append(last)
        marker = self.path / 'retention.json'
        count = sum(v for k, v in self.counts.items() if k not in ('run_end', 'health'))
        self.issues.extend(recording_issues(end, corrupt, count, read_json(marker) if marker.exists() else {}))
        if (self.path / 'retention.tmp').exists():
            self.issues.append('日志清理尚未完成')
        if self._legacy_clock and self._origin is not None:
            self.issues.append('部分记录缺少单调时钟')
        check_cancel(cancel)
        self.sessions = sessions_from(lifecycle, list(detector_windows(console_lines(self.path))))
        self._validate()
        if progress:
            progress(100)

    def _signature(self):
        paths = [p for p in self.path.iterdir() if p.name in
                 ('manifest.json', 'retention.json', 'retention.tmp', 'console.log')
                 or p.match('records-*.jsonl') or p.match('console.log.*')]
        result = {}
        for path in paths:
            stat = path.stat()
            result[path] = stat.st_ino, stat.st_size, stat.st_mtime_ns
        return result

    def _validate(self):
        try:
            if self._signature() == self._snapshot:
                return
        except FileNotFoundError:
            pass
        raise ValueError('运行日志已变化，请重新读取')

    @property
    def clock_source(self):
        return 'monotonic' if self._origin is not None else 'wall_time'

    def _normalize_time(self, row, *, indexing=False):
        # Keep a wall-time anchor for display. Durations and pause boundaries
        # then advance with the same process clock, even during system clock changes.
        mono = row.get('monotonic')
        if not number(mono):
            if indexing and row['kind'] not in ('health', 'run_end'):
                self._legacy_clock = True
            return
        wall = row['wall_time']
        if self._origin is None:
            self._origin = wall, mono
        start, first = self._origin
        t = start + (mono - first)
        if indexing and abs(wall-t) > 2 and '系统时钟异常跳变' not in self.issues:
            self.issues.append('系统时钟异常跳变')
        row['wall_time'] = t

    def rows(self, start, end, cancel=None, progress=None, *, session=None):
        check_cancel(cancel)
        self._validate()
        blocks = [b for b in self.blocks if b.high >= start and b.low <= end]
        current = stream = None
        try:
            for i, block in enumerate(blocks):
                check_cancel(cancel)
                if progress:
                    progress(i * 100 // len(blocks))
                if current != block.path:
                    if stream:
                        stream.close()
                    current = block.path
                    stream = current.open('rb')
                stream.seek(block.offset)
                chunk = stream.read(block.size)
                if len(chunk) != block.size or hashlib.sha256(chunk).digest() != block.digest:
                    raise ValueError('运行日志已变化，请重新读取')
                for row_id, line in enumerate(chunk.splitlines(), block.first_row):
                    # Adjacent stops and starts can have the same wall clock on Windows.
                    if session is not None and (
                        (session.first_row is not None and row_id < session.first_row)
                        or (session.last_row is not None and row_id > session.last_row)
                    ):
                        continue
                    row = decode(line)
                    if row:
                        self._normalize_time(row)
                    if row and start <= row['wall_time'] <= end:
                        yield row
            self._validate()
            if progress:
                progress(100)
        finally:
            if stream:
                stream.close()
