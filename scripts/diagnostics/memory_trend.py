"""长跑内存趋势：python scripts/diagnostics/memory_trend.py RUN_DIRECTORY [--csv OUT] [--plot OUT.png]

只读 records-*.jsonl 里每 5 秒一条的 health 行，判断内存是平稳、缓慢上涨还是阶跃上涨：
- private_bytes（提交量）是主指标；RSS 会被系统修剪工作集，单看会误判。旧记录没有时退回 RSS。
- py_blocks 同步上涨说明是 Python 对象泄漏；只有提交量涨说明在 OpenCV/torch 等原生内存。
- 阶跃（相邻采样跳升）附近的事件一并列出，用来对应地图切换、测谎、恢复等。
"""
import argparse
import csv
import json
from pathlib import Path
import sys

MB = 2 ** 20
NOISY_EVENTS = {'heartbeat', 'cast', 'estimated_kill', 'anchor_state', 'action_timing',
                'action_result', 'sweep_waypoint'}


def load(directory):
    """返回 (样本列表, 事件列表)；按行先做字符串过滤，免得 2GB 记录全部 json 解析。"""
    samples, events = [], []
    for path in sorted(Path(directory).glob('records-*.jsonl')):
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if '"kind":"health"' in line[:40]:
                    row = json.loads(line)
                    data = row['data']
                    process = data.get('process', {})
                    combat = data.get('combat') or {}
                    recorder = data.get('recorder') or {}
                    samples.append({
                        't': row['monotonic'],
                        'rss': process.get('rss_bytes'),
                        'private': process.get('private_bytes'),
                        'peak_wset': process.get('peak_wset_bytes'),
                        'py_blocks': process.get('py_blocks'),
                        'xpu': process.get('xpu_reserved_bytes'),
                        'threads': process.get('threads'),
                        'handles': process.get('handles'),
                        'running': bool(combat.get('running')),
                        'queued': recorder.get('queued'),
                        'map_id': data.get('map_id')})
                elif '"kind":"event"' in line[:40]:
                    row = json.loads(line)
                    data = row['data']
                    name = data.get('kind') or data.get('type') or '?'
                    if name not in NOISY_EVENTS:
                        events.append((row['monotonic'], name))
    return samples, events


def slope_per_hour(points):
    """最小二乘斜率（单位/小时）；点数不足返回 None。"""
    if len(points) < 3:
        return None
    n = len(points)
    mx = sum(t for t, _ in points) / n
    my = sum(v for _, v in points) / n
    var = sum((t-mx) ** 2 for t, _ in points)
    if var <= 0:
        return None
    return sum((t-mx) * (v-my) for t, v in points) / var * 3600


def series(samples, key, start=None):
    return [(s['t'], s[key]) for s in samples
            if isinstance(s[key], (int, float)) and (start is None or s['t'] >= start)]


def median(values):
    values = sorted(values)
    return values[len(values) // 2] if values else None


def analyze(samples, events, *, warmup_min=10., window_min=15., step_mb=150., leak_mb_h=50.):
    if not samples:
        return {'error': '没有 health 记录'}
    t0, t1 = samples[0]['t'], samples[-1]['t']
    primary = 'private' if any(isinstance(s['private'], (int, float)) for s in samples) else 'rss'
    start = t0 + warmup_min * 60
    steady = [s for s in samples if s['t'] >= start]
    result = {'primary': primary, 'span_min': (t1-t0) / 60, 'samples': len(samples),
              'running_min': sum(1 for s in samples if s['running']) * 5 / 60,
              'warmup_min': warmup_min, 'metrics': {}}
    mid = start + (t1-start) / 2
    for key in ('private', 'rss', 'py_blocks', 'xpu', 'threads', 'handles'):
        points = series(samples, key)
        if not points:
            continue
        scale = MB if key in ('private', 'rss', 'xpu') else 1
        late = series(samples, key, start)
        values = [v for _, v in points]
        result['metrics'][key] = {
            'unit': 'MB' if scale == MB else '',
            'first': values[0] / scale, 'last': values[-1] / scale,
            'min': min(values) / scale, 'max': max(values) / scale,
            'slope_h': None if slope_per_hour(late) is None else slope_per_hour(late) / scale,
            'slope_first_half_h': _scaled(slope_per_hour([p for p in late if p[0] < mid]), scale),
            'slope_second_half_h': _scaled(slope_per_hour([p for p in late if p[0] >= mid]), scale)}
    # 分窗中位数：看是先涨后平（缓存填满）还是一直线性涨（泄漏）
    windows = []
    width = window_min * 60
    edge = t0
    while edge < t1:
        chunk = [s for s in samples if edge <= s['t'] < edge + width]
        if chunk:
            row = {'from_min': (edge-t0) / 60,
                   'running': sum(s['running'] for s in chunk) / len(chunk)}
            for key in ('private', 'rss', 'py_blocks', 'threads', 'handles'):
                value = median([s[key] for s in chunk if isinstance(s[key], (int, float))])
                row[key] = None if value is None else (value / MB if key in ('private', 'rss') else value)
            windows.append(row)
        edge += width
    result['windows'] = windows
    # 阶跃：相邻两次采样主指标跳升超过 step_mb，列出前后 30 秒内的事件
    steps = []
    for before, after in zip(samples, samples[1:]):
        a, b = before[primary], after[primary]
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and (b-a) / MB >= step_mb:
            near = sorted({name for t, name in events if before['t']-30 <= t <= after['t']+30})
            steps.append({'at_min': (after['t']-t0) / 60, 'delta_mb': (b-a) / MB,
                          'running': after['running'], 'events': near})
    result['steps'] = steps
    result['verdict'] = _verdict(result, leak_mb_h, steady)
    return result


def _scaled(value, scale):
    return None if value is None else value / scale


def _verdict(result, leak_mb_h, steady):
    metric = result['metrics'].get(result['primary'], {})
    slope, late = metric.get('slope_h'), metric.get('slope_second_half_h')
    steady_h = len(steady) * 5 / 3600
    notes = []
    if steady_h < 1.5:
        notes.append(f'预热后只有 {steady_h:.1f} 小时数据，趋势判断不可靠（建议 ≥2 小时）')
    if slope is None:
        return {'level': 'unknown', 'notes': notes + ['样本不足']}
    if slope >= leak_mb_h and (late is None or late >= leak_mb_h / 2):
        level = 'leak_suspected'
        notes.append(f'{result["primary"]} 预热后持续上涨 {slope:.0f} MB/h，后半段仍 {late or 0:.0f} MB/h')
    elif slope >= leak_mb_h:
        level = 'plateau'
        notes.append(f'前段上涨 {slope:.0f} MB/h，后半段放缓到 {late or 0:.0f} MB/h，更像缓存填满后趋稳')
    else:
        level = 'stable'
        notes.append(f'{result["primary"]} 预热后斜率 {slope:.0f} MB/h，低于 {leak_mb_h:.0f} MB/h 门限')
    # 临时峰值：先冲高再回落（10-30 长跑前 25 分钟 2.8→7.4GB，45 分钟后稳在 5.1GB）
    tail = [w[result['primary']] for w in result['windows'][-max(1, len(result['windows'])//3):]
            if w[result['primary']] is not None]
    if tail and metric.get('max') is not None and metric['max'] - median(tail) >= 500:
        notes.append(f'临时峰值 {metric["max"]:.0f}MB，比末段中位数 {median(tail):.0f}MB 高 '
                     f'{metric["max"]-median(tail):.0f}MB（峰值后已回落，看 steps 和曲线定位时间）')
    blocks = result['metrics'].get('py_blocks', {})
    if blocks.get('slope_h') is not None and blocks.get('first'):
        growth = blocks['slope_h'] / blocks['first'] * 100
        notes.append(f'Python 分配块 {growth:+.1f}%/h（'
                     + ('同步上涨，优先查 Python 对象累积' if growth > 5 else '基本平稳，增长多在原生内存') + '）')
    for key in ('threads', 'handles'):
        metric = result['metrics'].get(key, {})
        if metric.get('slope_h') is not None and metric['slope_h'] > 5:
            notes.append(f'{key} 每小时增加 {metric["slope_h"]:.0f}，可能有线程/句柄未回收')
    if result['steps']:
        notes.append(f'发现 {len(result["steps"])} 次阶跃上涨，见 steps')
    return {'level': level, 'notes': notes}


def report(directory, result):
    lines = [f'## {Path(directory).name}']
    if 'error' in result:
        return '\n'.join(lines + [result['error']])
    lines.append(f'时长 {result["span_min"]:.0f} 分钟（战斗中 {result["running_min"]:.0f} 分钟），'
                 f'{result["samples"]} 条 health，主指标 {result["primary"]}，预热排除前 {result["warmup_min"]:.0f} 分钟')
    lines.append(f'结论：{result["verdict"]["level"]}')
    lines += [f'  - {note}' for note in result['verdict']['notes']]
    lines.append('指标            起始      结束      最小      最大   斜率/h  前半/h  后半/h')
    fmt = lambda v: '-' if v is None else f'{v:.0f}'
    for key, m in result['metrics'].items():
        lines.append(f'{key + (" " + m["unit"] if m["unit"] else ""):<13}' + ''.join(
            f'{fmt(m[k]):>9}' for k in ('first', 'last', 'min', 'max'))
            + ''.join(f'{fmt(m[k]):>8}' for k in ('slope_h', 'slope_first_half_h', 'slope_second_half_h')))
    lines.append('分窗中位数（分钟起点 / 战斗占比 / private MB / rss MB / py_blocks / 线程 / 句柄）')
    for w in result['windows']:
        lines.append(f'  {w["from_min"]:>5.0f}  {w["running"]:>4.0%}  {fmt(w["private"]):>7}  {fmt(w["rss"]):>7}'
                     f'  {fmt(w["py_blocks"]):>9}  {fmt(w["threads"]):>4}  {fmt(w["handles"]):>5}')
    for step in result['steps'][:20]:
        lines.append(f'  阶跃 {step["at_min"]:.1f} 分 +{step["delta_mb"]:.0f}MB '
                     f'{"战斗中" if step["running"] else "未战斗"} 附近事件：{", ".join(step["events"]) or "无"}')
    return '\n'.join(lines)


def write_csv(path, samples):
    t0 = samples[0]['t'] if samples else 0
    with open(path, 'w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        keys = ('rss', 'private', 'peak_wset', 'py_blocks', 'xpu', 'threads', 'handles', 'running', 'queued', 'map_id')
        writer.writerow(('minute',) + keys)
        for s in samples:
            writer.writerow((round((s['t']-t0) / 60, 3),) + tuple(s[k] for k in keys))


def plot(path, samples, result):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    t0 = samples[0]['t']
    fig, (top, bottom) = plt.subplots(2, 1, sharex=True, figsize=(11, 6))
    for key in ('private', 'rss'):
        points = series(samples, key)
        if points:
            top.plot([(t-t0) / 60 for t, _ in points], [v / MB for _, v in points], label=key, lw=1)
    for step in result.get('steps', []):
        top.axvline(step['at_min'], color='red', alpha=.3, lw=1)
    top.set_ylabel('MB')
    top.legend()
    points = series(samples, 'py_blocks')
    if points:
        bottom.plot([(t-t0) / 60 for t, _ in points], [v for _, v in points], color='green', lw=1)
    bottom.set_ylabel('py_blocks')
    bottom.set_xlabel('minutes')
    top.set_title(f'{result.get("verdict", {}).get("level", "")}')
    fig.tight_layout()
    fig.savefig(path, dpi=110)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('directories', nargs='+')
    parser.add_argument('--warmup-min', type=float, default=10.)
    parser.add_argument('--window-min', type=float, default=15.)
    parser.add_argument('--step-mb', type=float, default=150.)
    parser.add_argument('--leak-mb-h', type=float, default=50.)
    parser.add_argument('--csv', help='单个目录时导出全部样本')
    parser.add_argument('--plot', help='单个目录时输出曲线 PNG')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if not sys.stdout.isatty():   # 管道/重定向时 Windows 默认 GBK，中文会乱码
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    for directory in args.directories:
        samples, events = load(directory)
        result = analyze(samples, events, warmup_min=args.warmup_min, window_min=args.window_min,
                         step_mb=args.step_mb, leak_mb_h=args.leak_mb_h)
        print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else report(directory, result))
        if args.csv and samples:
            write_csv(args.csv, samples)
        if args.plot and samples:
            plot(args.plot, samples, result)


if __name__ == '__main__':
    main()
