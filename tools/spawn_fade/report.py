"""淡入期识别（perception.spawn_fade）实机效果报告。

    python -m tools.spawn_fade.report                       # 最近一次运行
    python -m tools.spawn_fade.report <运行目录> [<运行目录> ...]

- 认出：淡入期识别第一次认出的新怪数；
- 提前量：同一条轨迹，主检测器第一次认出比淡入期识别晚多久；
- 幽灵：淡入期识别认出、之后主检测器一直没认出也没死的轨迹（疑似认错）；
- 按键→死亡：淡入认出的新怪 vs 主检测器认出的新怪 vs 老怪。淡入组明显更长 = 出手时怪还在无敌帧，
  把 threshold 调高或用 spawn_wait_ms 延后出手；
- P18 正常打怪分钟的击杀数、淡入期识别耗时、CPU。
"""
from __future__ import annotations

import argparse
import bisect
import glob
import json
from pathlib import Path
import statistics
import sys

from src.common.config import ROOT

RUN_LOGS = ROOT/'.runtime'/'run_logs'


def q(values, unit='ms'):
    if not values:
        return '—'
    v = sorted(values)
    return f'中位 {statistics.median(v):.0f}{unit}（p25 {v[len(v)//4]:.0f} / p75 {v[3*len(v)//4]:.0f}，{len(v)} 次）'


def center(box):
    return box[0] + box[2]/2, box[1] + box[3]/2


def read(run):
    fades, frames, rows, casts, kills, health = [], [], {}, [], [], []
    for path in sorted(glob.glob(str(Path(run)/'records-*.jsonl'))):
        for line in open(path, encoding='utf-8'):
            if '"kind":"spawn_fade"' in line:
                record = json.loads(line)
                if record.get('kind') == 'spawn_fade':
                    fades.append(record['data'])
            elif '"mob_tracks"' in line:
                data = json.loads(line)['data']
                frames.append((data['timestamp'], data['context']['mode'], data['pose'].get('platform')))
                if data['context']['mode'] in ('idle', 'paused'):
                    continue
                for row in data['mobs']:
                    rows.setdefault(row[0], []).append((data['timestamp'], row[6], row[7], row[13]))
            elif '"kind":"health"' in line:
                data = json.loads(line)['data']
                if (data.get('combat') or {}).get('running'):
                    t = data.get('timings', {})
                    health.append((t.get('spawn_fade', {}).get('mean'), t.get('spawn_fade', {}).get('p95'),
                                   t.get('mobs', {}).get('mean'), (data.get('process') or {}).get('cpu_percent'),
                                   (data.get('perception') or {}).get('fps')))
            elif '"cast"' in line or '"estimated_kill"' in line:
                data = json.loads(line).get('data', {})
                if data.get('kind') == 'cast':
                    casts.append((data['cast_time'], tuple(data.get('track_ids') or ())))
                elif data.get('kind') == 'estimated_kill':
                    kills.append(data['timestamp'])
    return fades, frames, rows, casts, sorted(kills), health


def report(run):
    fades, frames, rows, casts, kills, health = read(run)
    lines = [f'## {Path(run).name}']
    by_ts = {}
    for f in fades:
        by_ts.setdefault(f['timestamp'], []).append(f['bbox'])

    def fade_update(ts, box):
        return any(abs(center(b)[0] - center(box)[0]) <= 3 and abs(center(b)[1] - center(box)[1]) <= 3
                   for b in by_ts.get(ts, ()))
    fade_first, main_first, leads, ghosts = [], [], [], 0
    for tid, items in rows.items():
        fresh = [(ts, action, box) for ts, action, age, box in items if age == 0 and not str(action).startswith('die')]
        if not fresh:
            continue
        died = next((ts for ts, action, _, _ in items if str(action).startswith('die')), None)
        first_ts, _, first_box = fresh[0]
        if fade_update(first_ts, first_box):
            main = next((ts for ts, _, box in fresh if not fade_update(ts, box)), None)
            if main is None and died is None:
                ghosts += 1
            if main is not None:
                leads.append((main - first_ts) * 1000)
            fade_first.append((tid, first_ts, died))
        else:
            main_first.append((tid, first_ts, died))
    new_hits = sum(1 for f in fades if f.get('new'))
    lines.append(f'淡入期识别：记录 {len(fades)} 条，新认出 {new_hits} 次；由它先认出的轨迹 {len(fade_first)} 条，'
                 f'其中主检测器之后接手 {len(leads)} 条，幽灵（主检测器始终没认出、也没死）{ghosts} 条')
    lines.append(f'提前量（主检测器第一次认出 − 淡入期第一次认出）：{q(leads)}')

    first_cast = {}
    for cast_time, ids in casts:                 # 每条轨迹第一次被当作出手目标的时刻
        for tid in ids:
            first_cast.setdefault(tid, cast_time)

    def cast_to_die(group):
        return [(died - first_cast[tid]) * 1000 for tid, first, died in group
                if died is not None and tid in first_cast and 0 < died - first_cast[tid] < 1.5]
    lines.append(f'按键→死亡 淡入认出的新怪：{q(cast_to_die(fade_first))}')
    lines.append(f'按键→死亡 主检测器认出的怪：{q(cast_to_die(main_first))}')
    lines.append(f'认出→死亡 淡入认出的：{q([(d - f) * 1000 for _, f, d in fade_first if d and d - f < 3])}；'
                 f'主检测器认出的：{q([(d - f) * 1000 for _, f, d in main_first if d and d - f < 3])}')
    frames.sort()
    fts = [f[0] for f in frames]
    per_minute = []
    if frames:
        a = frames[0][0]
        while a + 60 <= frames[-1][0]:
            i, j = bisect.bisect_left(fts, a), bisect.bisect_left(fts, a + 60)
            seg = frames[i:j]
            if len(seg) > 300 and all(m in ('stationary', 'patrol') and p == 18 for _, m, p in seg):
                per_minute.append(bisect.bisect_left(kills, a + 60) - bisect.bisect_left(kills, a))
            a += 60
    if per_minute:
        v = sorted(per_minute)
        lines.append(f'P18 正常打怪 {len(v)} 分钟：击杀/分 中位 {v[len(v)//2]}、p90 {v[9*len(v)//10]}、最高 {v[-1]}')
    if health:
        cols = list(zip(*health))
        med = lambda c: statistics.median([x for x in c if x is not None]) if any(x is not None for x in c) else None
        lines.append(f'耗时：淡入期识别 均值中位 {med(cols[0])}ms、p95 中位 {med(cols[1])}ms；怪物识别 {med(cols[2])}ms；'
                     f'CPU {med(cols[3])}%；识别频率 {med(cols[4])}/秒')
    by_point = {}
    for f in fades:
        if f.get('new'):
            by_point[f['point']] = by_point.get(f['point'], 0) + 1
    lines.append(f'各刷新点新认出次数：{dict(sorted(by_point.items()))}')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs', nargs='*', type=Path)
    args = parser.parse_args(argv)
    runs = args.runs or sorted((p for p in RUN_LOGS.iterdir() if p.is_dir()), key=lambda p: p.name)[-1:]
    if not runs:
        print(f'没有运行日志：{RUN_LOGS}')
        return 1
    for run in runs:
        print(report(run))
        print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
