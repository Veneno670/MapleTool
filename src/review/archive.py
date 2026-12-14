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


class Archive:
    """A snapshot of one process. Never retain raw observations or private config."""
    def __init__(self, directory, cancel=None, progress=None):
        self.path = Path(directory)
        meta = read_json(self.path / 'manifest.json')
        if meta.get('schema_version', 1) != 1:
            raise ValueError('运行日志版本不支持')
        hashes = meta.get('source_sha256')
        self.version = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:12] if hashes else ''
        self.started = meta.get('started_at')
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
                        check_cancel(cancel)
                        if progress:
                            progress(min(99, done * 100 // max(total, 1)))
                        block = Block(path, offset, row_id)
                        self.blocks.append(block)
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
        if last is not None and (not lifecycle or last is not lifecycle[-1]):
            lifecycle.append(last)
        marker = self.path / 'retention.json'
        count = sum(v for k, v in self.counts.items() if k not in ('run_end', 'health'))
        self.issues.extend(recording_issues(end, corrupt, count, read_json(marker) if marker.exists() else {}))
        check_cancel(cancel)
        self.sessions = sessions_from(lifecycle, list(detector_windows(console_lines(self.path))))
        if progress:
            progress(100)

    def rows(self, start, end, cancel=None, progress=None, *, session=None):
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
                if len(chunk) != block.size:
                    raise ValueError('运行日志已变化，请重新读取')
                for row_id, line in enumerate(chunk.splitlines(), block.first_row):
                    # Adjacent stops and starts can have the same wall clock on Windows.
                    if session is not None and (
                        (session.first_row is not None and row_id < session.first_row)
                        or (session.last_row is not None and row_id > session.last_row)
                    ):
                        continue
                    row = decode(line)
                    if row and start <= row['wall_time'] <= end:
                        yield row
            if progress:
                progress(100)
        finally:
            if stream:
                stream.close()
