"""离开定点平台到回位的时间线：python scripts/diagnostics/recovery_timeline.py RUN_DIRECTORY [--anchor 18]

每一段从「稳定站到定点平台以外」开始，到「重新稳定站回定点平台并到位」结束，列出：
- 稳定平台序列（读数持续 ≥0.3s 才算到达，过滤小地图黄点抖动）；
- 动作派发/结束、每一跳的结果与耗时、途中清怪（起止、放技能次数）；
- 发呆时段：站在平台上、没有按任何键、超过 0.5s；
- 定位质量：本段定位丢失行数与每个平台上的丢失比例、小地图证据截图份数。
定位记录按 5Hz 采样但识别状态变化的帧总会记录，丢失比例偏高，只适合相互比较。
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

NOISY = {'heartbeat', 'cast', 'estimated_kill', 'sweep_waypoint'}
STABLE_S = .3
IDLE_S = .5


def load(directory):
    locs, events = [], []
    for path in sorted(Path(directory).glob('records-*.jsonl')):
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                head = line[:30]
                if '"kind":"localization"' in head:
                    row = json.loads(line)
                    data, pose = row['data'], row['data']['pose']
                    context = data.get('context') or {}
                    locs.append({'t': row['monotonic'], 'ok': pose['ok'], 'reason': pose['reason'],
                                 'platform': pose['platform'], 'rope': pose['rope'], 'x': pose['x'],
                                 'y': pose['feet_y'], 'keys': tuple(data.get('keys') or ()),
                                 'mode': context.get('mode'), 'anchor': context.get('anchor')})
                elif '"kind":"event"' in head:
                    row = json.loads(line)
                    data = row['data']
                    if data.get('kind') not in NOISY:
                        # 途中清怪事件在动作结束后才补发，用事件自带的发生时间（同一 perf_counter 时钟）
                        when = data.get('timestamp') if str(data.get('kind', '')).startswith('recovery_clear') \
                            else row['monotonic']
                        events.append((float(when if when is not None else row['monotonic']), data))
    return locs, events


def stable_platforms(locs):
    """[(到达时间, 平台)]：同一平台读数持续 STABLE_S 才算到达；空中/丢失不打断计时。"""
    result, candidate, since = [], None, None
    for row in locs:
        if not row['ok'] or row['platform'] is None:
            continue
        if row['platform'] != candidate:
            candidate, since = row['platform'], row['t']
        if row['t'] - since >= STABLE_S and (not result or result[-1][1] != candidate):
            result.append((since, candidate))
    return result


def active_runs(locs):
    """会话进行中的连续定位行；暂停/停止（或记录中断 >1s）处切开，手动操作不算进回位。"""
    runs, current = [], []
    for row in locs:
        if row['mode'] in (None, 'idle', 'paused') or (current and row['t'] - current[-1]['t'] > 1.):
            if current:
                runs.append(current)
            current = []
            if row['mode'] in (None, 'idle', 'paused'):
                continue
        current.append(row)
    if current:
        runs.append(current)
    return runs


def episodes(locs, anchor):
    """[(离开时刻, 结束时刻, 是否回到定点平台, 本段定位行)]。"""
    spans = []
    for run in active_runs(locs):
        start = None
        for t, platform in stable_platforms(run):
            if platform != anchor and start is None:
                start = t
            elif platform == anchor and start is not None:
                spans.append((start, t, True, [r for r in run if start - 1 <= r['t'] <= t + 1]))
                start = None
        if start is not None:   # 会话在回位前被暂停/停止
            spans.append((start, run[-1]['t'], False, [r for r in run if r['t'] >= start - 1]))
    return spans


def idle_gaps(locs):
    gaps, since = [], None
    for row in locs:
        idle = row['ok'] and row['platform'] is not None and not row['keys']
        if idle and since is None:
            since = row['t']
        elif not idle and since is not None:
            if row['t'] - since >= IDLE_S:
                gaps.append((since, row['t']))
            since = None
    return gaps


def evidence_count(directory, t0, t1):
    root = Path(directory).parents[1] / 'shots' / 'minimap'
    if not root.is_dir():
        return Counter()
    found = Counter()
    for path in root.glob('*.json'):
        try:
            meta = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            continue
        if t0 - 2 <= meta.get('timestamp', -1) <= t1 + 2:
            found[meta.get('reason')] += 1
    return found


def describe(event):
    kind = event.get('kind') or event.get('type')
    if kind == 'action_result':
        steps = event.get('motion_steps') or []
        hops = ', '.join(f"P{s['from']}→P{s['to']} {s['action']} {'✓' if s['ok'] else '✗ ' + (s.get('reason') or '')}"
                         f" {s.get('elapsed', 0):.2f}s" for s in steps)
        timing = event.get('timing') or {}
        span = ''
        if 'dispatch' in timing and timing.get('worker_end'):
            span = f" 用时 {timing['worker_end']-timing['dispatch']:.2f}s"
        return (f"动作结束 [{event.get('owner')}/{event.get('action', '')}] "
                f"{'成功' if event.get('ok') else '失败 ' + str(event.get('reason'))}{span}"
                + (f"\n            跳跃：{hops}" if hops else ''))
    if kind == 'action_timing':
        return None
    if kind == 'return_episode':
        top = sorted((event.get('time_by') or {}).items(), key=lambda kv: -sum(kv[1].values()))[:4]
        return (f"回位记录：{'回位' if event.get('returned') else '未回位'} 用时 {event.get('duration_s')}s"
                f"（规划 {event.get('planned_s')}s，没按键 {event.get('idle_s')}s）；耗时最多："
                + '，'.join(f"{label} {v['active']+v['idle']:.1f}s" for label, v in top))
    if kind == 'anchor_state':
        return f"定点状态 {event['from']}→{event['to']}（{event.get('reason')}）"
    if kind == 'patrol_off_route':
        return f"偏离路线：在 P{event.get('from_platform')}，预计回位 {event.get('estimate_s', 0):.1f}s"
    if kind == 'recovery_clear_cast':
        return f"  途中清怪放技能 P{event.get('platform')} 目标 {len(event.get('track_ids') or [])} 只"
    if kind in ('recovery_clear_start', 'recovery_clear_end'):
        extra = '' if kind.endswith('start') else (f"（{event.get('reason')}，放 {event.get('casts')} 次，"
                                                    f"{event.get('elapsed_s', 0):.2f}s）")
        return f"  {'开始' if kind.endswith('start') else '结束'}途中清怪 P{event.get('platform')}{extra}"
    if kind and kind.startswith('recovery_'):
        command = (event.get('command') or {}).get('kind')
        return f"{kind} 级别 {event.get('level')}" + (f" 指令 {command}" if command else '') + \
               (f" 结果 {event.get('result')}" if event.get('result') else '') + \
               (f" verified={event.get('verified')}" if 'verified' in event else '')
    brief = {k: v for k, v in event.items() if k not in ('ts', 'wall_time', 'timestamp', 'type')}
    return json.dumps(brief, ensure_ascii=False)[:200]


def report(directory, anchor):
    locs, events = load(directory)
    if anchor is None:
        anchors = Counter(tuple(r['anchor'])[0] for r in locs if r['anchor'])
        anchor = anchors.most_common(1)[0][0] if anchors else None
    if anchor is None:
        return '找不到定点平台（不是定点巡逻？可用 --anchor 指定）'
    lines = [f'## {Path(directory).name}  定点平台 P{anchor}']
    spans = episodes(locs, anchor)
    if not spans:
        return '\n'.join(lines + ['没有离开定点平台的片段'])
    for index, (t0, t1, returned, window) in enumerate(spans, 1):
        path = [(t, p) for t, p in stable_platforms(window) if t0 - .01 <= t <= t1 + .01]
        lines.append(f'\n### 第 {index} 段：离开 P{anchor} 后 {t1-t0:.1f}s '
                     + (f'回到 P{anchor}' if returned else '会话暂停/停止，未回位'))
        hops = []
        for (ta, pa), (tb, pb) in zip(path, path[1:]):
            hops.append(f'P{pa}({tb-ta:.1f}s)')
        lines.append('路径：' + ' → '.join(hops + [f'P{path[-1][1]}']) if path else '路径：-')
        lost = [r for r in window if not r['ok']]
        per = Counter(r['platform'] for r in window if r['ok'])
        last, lost_on = None, Counter()
        for r in window:
            if r['ok'] and r['platform'] is not None:
                last = r['platform']
            elif not r['ok']:
                lost_on[last] += 1
        quality = ', '.join(f'P{p} {lost_on[p]}/{per[p]+lost_on[p]}' for p in sorted(set(per) | set(lost_on), key=str)
                            if p is not None and lost_on[p])
        lines.append(f"定位丢失：{len(lost)}/{len(window)} 行" + (f"（{quality}）" if quality else '')
                     + f"；证据截图 {dict(evidence_count(directory, t0, t1)) or '无'}")
        gaps = [g for g in idle_gaps(window) if g[1] > t0 and g[0] < t1]
        if gaps:
            lines.append('发呆（站着没按键 ≥0.5s）：' + ', '.join(
                f'{a-t0:+.1f}~{b-t0:+.1f}s({b-a:.1f}s)' for a, b in gaps)
                + f'，合计 {sum(b-a for a, b in gaps):.1f}s')
        lines.append('时间线（相对离开时刻）：')
        marks = [(t, f'到达 P{p}') for t, p in path]
        marks += [(t, text) for t, e in events if t0 - 3 <= t <= t1 + 1 for text in [describe(e)] if text]
        for t, text in sorted(marks, key=lambda m: m[0]):
            lines.append(f'  {t-t0:+7.2f}s  {text}')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('directory')
    parser.add_argument('--anchor', type=int, help='定点平台编号；默认取记录里的定点锚点')
    args = parser.parse_args()
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(report(args.directory, args.anchor))


if __name__ == '__main__':
    main()
