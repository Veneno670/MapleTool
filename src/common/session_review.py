"""Shared time accounting for historical runs. All boundaries use record wall_time."""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re


def coverage(kills, confirmed):
    return len(kills & confirmed) / len(confirmed) if confirmed else None


def merge(spans):
    result = []
    for a, b in sorted(spans):
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], b))
        else:
            result.append((a, b))
    return result


@dataclass
class Session:
    start: float
    end: float
    info: dict
    stop: dict = field(default_factory=dict)
    pauses: list = field(default_factory=list)
    detector: list = field(default_factory=list)
    complete: bool = False
    issues: list = field(default_factory=list)
    first_row: int | None = None
    last_row: int | None = None

    @property
    def active(self):
        return max(0., self.end - self.start - sum(b-a for a, b in self.pauses))

    def contains(self, t):
        return self.start <= t <= self.end and not any(a <= t < b for a, b in self.pauses)


def sessions_from(records, detector=()):
    """Close an open pause at stop. Repeated pauses can indicate a change of reason."""
    sessions = []
    current = pause = lie = None
    last = None

    def finish(t, stop=None, row_id=None):
        nonlocal current, pause, lie
        current.last_row = row_id
        current.end = max(t, current.start)
        current.stop = stop or {}
        current.complete = stop is not None and t >= current.start
        if not current.complete:
            current.issues.append('缺少有效停止事件')
        if pause is not None:
            current.pauses.append((pause, current.end))
        if lie is not None:
            current.detector.append((lie, current.end))
        # Console transitions in old archives may straddle a session boundary.
        current.detector = merge(current.detector + [
            (max(a, current.start), min(b, current.end)) for a, b in detector])
        current.pauses = merge([(max(a, current.start), min(b, current.end))
                                for a, b in current.pauses + current.detector])
        sessions.append(current)
        current = pause = lie = None

    for row in records:
        t = row['wall_time']
        last = t if last is None else max(last, t)
        if row['kind'] != 'event':
            continue
        d = row['data']
        row_id = row.get('_row_id')
        kind = d.get('kind')
        if kind == 'session_start':
            if current:
                finish(t, row_id=None if row_id is None else row_id-1)
            current = Session(t, t, d, first_row=row_id)
        elif current:
            if t < current.end:
                if '事件时间倒退' not in current.issues:
                    current.issues.append('事件时间倒退')
            current.end = max(current.end, t)
            if kind == 'session_stop':
                finish(t, d, row_id)
            elif kind == 'session_pause':
                if pause is None:
                    pause = t
                if d.get('reason') == 'lie_detector_pause' and lie is None:
                    lie = t
            elif kind == 'session_resume':
                if pause is None:
                    current.issues.append('缺少暂停起点')
                else:
                    current.pauses.append((pause, t))
                    if lie is not None:
                        current.detector.append((lie, t))
                    pause = lie = None
    if current:
        finish(last)
    return sessions


def wall_of(line):
    if not re.match(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} ', line):
        return None
    try:
        return datetime.strptime(line[:23], '%Y-%m-%d %H:%M:%S,%f').timestamp()
    except ValueError:
        return None


def detector_windows(console):
    begin = None
    for line in console:
        if '测谎状态' not in line:
            continue
        t = wall_of(line)
        if t is None:
            continue
        if begin is None and ('IDLE → COUNTDOWN' in line or '→ ACTIVE' in line):
            begin = t
        elif begin is not None and '→ IDLE' in line:
            yield begin, t + 1.
            begin = None


def console_lines(directory):
    path = Path(directory) / 'console.log'
    backups = sorted((p for p in path.parent.glob('console.log.*') if p.suffix[1:].isdigit()),
                     key=lambda p: int(p.suffix[1:]), reverse=True)
    for p in [*backups, path]:
        if p.is_file():
            with p.open(encoding='utf-8', errors='replace') as stream:
                for line in stream:
                    yield line.rstrip('\r\n')
