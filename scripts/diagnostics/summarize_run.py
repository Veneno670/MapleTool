"""Compare archived runs: python scripts/diagnostics/summarize_run.py RUN_DIRECTORY [...]."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path


def summarize(directory):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    counts, stops, events = Counter(), Counter(), Counter()
    groups = {}
    first = last = None
    end = None
    corrupt = 0
    health = {}
    for path in sorted(directory.glob('records-*.jsonl')):
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    corrupt += 1
                    continue
                kind, data = row['kind'], row['data']
                counts[kind] += 1
                timestamp = row.get('monotonic')
                if timestamp is not None:
                    first = timestamp if first is None else min(first, timestamp)
                    last = timestamp if last is None else max(last, timestamp)
                if kind == 'run_end':
                    end = data
                if kind == 'health':
                    health = data.get('recorder', {})
                if kind == 'event':
                    events[data.get('kind', data.get('type', '?'))] += 1
                    if data.get('kind') == 'session_stop' or data.get('type') == 'stop':
                        stops[data.get('reason', '?')] += 1
                if kind not in ('localization', 'perception'):
                    continue
                context = data.get('context', {})
                key = f"{kind}/{context.get('mode', '?')}/session-{context.get('session', '?')}"
                group = groups.setdefault(key, {'frames': 0, 'pose_ok': 0, 'visual': 0,
                    'estimated': 0, 'unusable': 0, 'reasons': Counter(), 'ms_sum': 0.,
                    'ms_max': 0., 'ms_hist': Counter(), 'age_max_s': 0., 'held': 0, 'ambiguous': 0})
                group['frames'] += 1
                group['pose_ok'] += bool(data.get('pose', {}).get('ok'))
                mm = data.get('pose', {}).get('minimap') or {}
                group['held'] += bool(mm.get('held'))
                group['ambiguous'] += bool(mm.get('ambiguous'))
                self_obs = data.get('self', {})
                position = self_obs.get('position')
                if position in ('visual', 'estimated', 'unusable'):
                    group[position] += 1
                reason = self_obs.get('reason') if kind == 'perception' else data.get('pose', {}).get('reason')
                group['reasons'][reason or 'ok'] += 1
                ms = float(data.get('processing_ms', 0))
                group['ms_sum'] += ms
                group['ms_max'] = max(group['ms_max'], ms)
                group['ms_hist'][min(60000, math.ceil(ms))] += 1
                group['age_max_s'] = max(group['age_max_s'], data.get('age_s', 0))
    for group in groups.values():
        n = group['frames']
        group['pose_ok_ratio'] = round(group['pose_ok']/n, 5)
        group['ms_mean'] = round(group.pop('ms_sum')/n, 3)
        hist = group.pop('ms_hist')
        cumulative = 0
        for ms, count in sorted(hist.items()):
            cumulative += count
            if cumulative >= math.ceil(n*.95):
                group['ms_p95_bucket_upper'] = ms
                break
    status = end or health
    retention_path = directory / 'retention.json'
    retention = json.loads(retention_path.read_text(encoding='utf-8')) if retention_path.exists() else {}
    complete = (end is not None and not corrupt and not status.get('dropped')
                and not status.get('write_errors') and not status.get('queued')
                and status.get('accepted') == status.get('written')
                and sum(n for kind, n in counts.items() if kind not in ('health', 'run_end')) == status.get('written')
                and not retention.get('removed_files'))
    return {'directory': str(directory), 'backend': manifest.get('backend'),
            'opencv_threads': manifest.get('opencv_threads'),
            'started_at': manifest.get('started_at'),
            'duration_s': round(last-first, 2) if first is not None else 0,
            'clean_recording': complete, 'end_marker': end is not None,
            'recorder': status, 'retention': retention, 'corrupt_lines': corrupt,
            'counts': counts, 'events': events, 'stop_reasons': stops, 'groups': groups}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directories', nargs='+', type=Path)
    args = parser.parse_args()
    print(json.dumps([summarize(path) for path in args.directories], ensure_ascii=False, indent=2))
