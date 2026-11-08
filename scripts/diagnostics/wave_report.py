"""刷怪节拍与残怪统计（11-09 清残怪对比用）：

    python scripts/diagnostics/wave_report.py RUN_DIRECTORY SESSION_EVENTS [RUN_DIRECTORY SESSION_EVENTS ...]

每组参数是一次运行的 run_logs 目录和其中一段战斗的 combat/*-events.jsonl。对每段战斗统计：
- 每分钟击杀（estimated_kill）、刷新轮数与周期；
- 每轮刷新前一刻选定平台一带（默认 P18～P20，按怪脚底 y 认平台）还活着的怪：平均数、分布、位置；
- 清残怪窗口里发起的追怪次数（chase_start 的 urgent）。
残怪只用 mob_tracks 离线算，清残怪前后口径相同（旧记录没有 wave 事件）。
"""
import argparse
import bisect
from collections import Counter
import glob
import json
from pathlib import Path
import statistics

# 200010111：P18 / P19 / P20 的平台表面 y
PLATFORM_Y = {18: -397., 19: -337., 20: -277.}


def platform_of(y, tolerance=15.):
    for pid, surface in PLATFORM_Y.items():
        if abs(y-surface) < tolerance:
            return pid
    return None


def load(run, session):
    events = [json.loads(line) for line in open(session, encoding='utf-8')]
    t0, t1 = events[0]['timestamp'], events[-1]['timestamp']
    frames = []
    for path in sorted(glob.glob(str(Path(run)/'records-*.jsonl'))):
        with open(path, encoding='utf-8') as stream:
            for line in stream:
                if '"kind":"mob_tracks"' not in line:
                    continue
                data = json.loads(line)['data']
                if t0 <= data['timestamp'] <= t1:
                    frames.append(data)
    frames.sort(key=lambda d: d['timestamp'])
    return events, frames


def waves_of(frames, gap_s=2., min_births=3):
    births, seen = [], set()
    for d in frames:
        for m in d['mobs']:
            tid, x, first = m[0], m[2], m[14]
            if tid in seen or x is None:
                continue
            seen.add(tid)
            if first is not None and first < .3:
                births.append(d['timestamp'])
    groups, current = [], []
    for t in births:
        if current and t-current[-1] > gap_s:
            groups.append(current)
            current = []
        current.append(t)
    if current:
        groups.append(current)
    return [g[0] for g in groups if len(g) >= min_births]


def report(run, session):
    events, frames = load(run, session)
    minutes = (events[-1]['timestamp']-events[0]['timestamp'])/60
    kills = sum(e['kind'] == 'estimated_kill' for e in events)
    starts = waves_of(frames)
    stamps = [d['timestamp'] for d in frames]
    left, where = [], Counter()
    for s in starts[1:]:
        i = bisect.bisect_left(stamps, s-.15)-1
        if i < 0:
            continue
        alive = [m for m in frames[i]['mobs'] if m[2] is not None and m[7] < .001
                 and not str(m[6]).startswith('die') and platform_of(m[3]) is not None]
        left.append(len(alive))
        for m in alive:
            where[(platform_of(m[3]), int(round(m[2]/50.)*50))] += 1
    gaps = [b-a for a, b in zip(starts, starts[1:]) if b-a < 12]
    chases = [e for e in events if e['kind'] == 'chase_start']
    return {
        'session': Path(session).name, 'minutes': round(minutes, 1), 'kills_per_min': round(kills/minutes, 2),
        'waves': len(starts), 'period_s': round(statistics.median(gaps), 3) if gaps else None,
        'left_mean': round(statistics.mean(left), 3) if left else None,
        'left_hist': dict(sorted(Counter(left).items())),
        'clear_share': round(sum(v == 0 for v in left)/len(left), 3) if left else None,
        'left_where': where.most_common(8),
        'chases': len(chases), 'urgent_chases': sum(bool(e.get('urgent')) for e in chases),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('pairs', nargs='+', help='RUN_DIRECTORY SESSION_EVENTS 成对给出')
    args = parser.parse_args()
    if len(args.pairs) % 2:
        parser.error('参数须成对：运行目录 + 战斗事件文件')
    for run, session in zip(args.pairs[::2], args.pairs[1::2]):
        r = report(run, session)
        print(f"== {r['session']}  {r['minutes']} 分钟")
        print(f"   每分钟击杀 {r['kills_per_min']}  刷新 {r['waves']} 轮（周期 {r['period_s']}s）")
        print(f"   刷新前残怪 平均 {r['left_mean']}  全清 {r['clear_share']:.0%}  分布 {r['left_hist']}")
        print(f"   残怪位置（平台, x）{r['left_where']}")
        print(f"   追怪 {r['chases']} 次，其中清残怪窗口 {r['urgent_chases']} 次")


if __name__ == '__main__':
    main()
