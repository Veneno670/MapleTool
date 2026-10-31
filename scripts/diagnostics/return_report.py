"""掉台回位汇总（跌落回位重做 阶段 0）：python scripts/diagnostics/return_report.py RUN_DIRECTORY [...] [--min-s 3]

读取各次运行里的 ``return_episode`` 事件（定点模式每次离开定点平台到回位一条），输出：
- 每一段：从哪个平台开始、是否回位、总用时与规划用时、路径、清怪、站着没按键的时间；
- 汇总：回位成功率、用时中位数 / p90、时间构成（按「正在做什么」归类，分有按键 / 没按键）；
- 每一跳的实测：次数、成功率、平均耗时、失败原因。
``--min-s`` 过滤掉很短的段（被击退一下马上站回），默认只看 ≥3 秒的。
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import sys


def load(directories):
    episodes = []
    for directory in directories:
        for path in sorted(Path(directory).glob('records-*.jsonl')):
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    if '"return_episode"' not in line or '"kind":"event"' not in line[:30]:
                        continue
                    data = json.loads(line)['data']
                    if data.get('kind') == 'return_episode':
                        episodes.append((Path(directory).name, data))
    return episodes


def percentile(values, q):
    values = sorted(values)
    if not values:
        return None
    index = min(len(values)-1, max(0, round(q*(len(values)-1))))
    return values[index]


def report(directories, min_s=3.):
    episodes = [(run, e) for run, e in load(directories) if e.get('duration_s', 0) >= min_s]
    if not episodes:
        return f'没有 ≥{min_s:g}s 的回位记录（需要阶段 0 之后的运行，且是定点模式）'
    lines = [f'## 掉台回位 {len(episodes)} 段（≥{min_s:g}s）', '']
    lines.append('| 运行 | 起点 | 结果 | 用时 | 规划 | 路径 | 清怪 | 没按键 |')
    lines.append('|---|---|---|---|---|---|---|---|')
    for run, e in episodes:
        path = '→'.join(f'P{p}' for p in e.get('path') or [])
        result = '回位' if e['returned'] else f"未回位（{e.get('end_reason')}）"
        planned = '-' if e.get('planned_s') is None else f"{e['planned_s']:.1f}s"
        lines.append(f"| {run[:15]} | P{e.get('first_platform')} | {result} | {e['duration_s']:.1f}s | {planned} "
                     f"| {path} | {e.get('clears', 0)} 次 {e.get('clear_s', 0):.1f}s | {e.get('idle_s', 0):.1f}s |")
    returned = [e for _, e in episodes if e['returned']]
    durations = [e['duration_s'] for e in returned]
    lines += ['', f'回位成功 {len(returned)}/{len(episodes)}'
              + (f"，用时中位数 {statistics.median(durations):.1f}s、p90 {percentile(durations, .9):.1f}s"
                 if durations else '')]

    total = sum(e['duration_s'] for _, e in episodes)
    by = defaultdict(lambda: [0., 0.])
    for _, e in episodes:
        for label, value in (e.get('time_by') or {}).items():
            by[label][0] += value.get('active', 0.)
            by[label][1] += value.get('idle', 0.)
    lines += ['', '### 时间构成（全部段合计）', '', '| 正在做什么 | 有按键 | 没按键 | 占比 |', '|---|---|---|---|']
    for label, (active, idle) in sorted(by.items(), key=lambda kv: -sum(kv[1])):
        lines.append(f'| {label} | {active:.1f}s | {idle:.1f}s | {(active+idle)/total*100:.0f}% |')

    hops = defaultdict(list)
    for _, e in episodes:
        for hop in e.get('hops') or ():
            hops[(hop.get('from'), hop.get('to'), hop.get('action'))].append(hop)
    if hops:
        lines += ['', '### 每一跳', '', '| 跳 | 次数 | 成功 | 平均耗时 | 失败原因 |', '|---|---|---|---|---|']
        for (a, b, action), items in sorted(hops.items(), key=lambda kv: (-len(kv[1]), str(kv[0]))):
            ok = sum(1 for h in items if h.get('ok'))
            elapsed = [h.get('elapsed') or 0. for h in items]
            reasons = Counter(h.get('reason') for h in items if not h.get('ok'))
            lines.append(f"| P{a}→P{b} {action} | {len(items)} | {ok}/{len(items)} | {statistics.mean(elapsed):.1f}s | "
                         + '；'.join(f'{r}×{n}' for r, n in reasons.most_common()) + ' |')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('directories', nargs='+')
    parser.add_argument('--min-s', type=float, default=3.)
    args = parser.parse_args()
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(report(args.directories, args.min_s))


if __name__ == '__main__':
    main()
