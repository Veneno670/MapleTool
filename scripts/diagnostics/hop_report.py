"""全部移动动作的逐跳统计（任何巡逻模式）：python scripts/diagnostics/hop_report.py RUN_DIRECTORY [...]

``return_report.py`` 只看定点掉台回位；这里读每条 ``action_result`` 里的 ``motion_steps``，
不分巡逻模式、不分发起者（巡逻 sweep / 脱困 unstuck），用来做改动后的回归对比：
- 每种动作、每一跳：次数、成功率、平均与最长耗时、失败原因；
- 失败原因汇总：卡住（按住方向不动 / 爬绳没有进展）、被击退、落错平台等各多少次；
- 出手延迟：怪进技能框那一帧 → 按下技能键（``cast.reaction_s``），框里的怪全没了 → 松键（``cast_release``）。
同一跳可能在多条记录里重复出现（动作结果与审计），按「起始时刻 + 边」去重。
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import sys


def load(directories):
    hops, owners, seen = [], Counter(), set()
    for directory in directories:
        for path in sorted(Path(directory).glob('records-*.jsonl')):
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    if 'motion_steps' not in line:
                        continue
                    data = json.loads(line).get('data') or {}
                    for step in data.get('motion_steps') or ():
                        samples = step.get('samples') or ()
                        key = (Path(directory).name, step.get('edge'),
                               samples[0][0] if samples else data.get('timestamp'), step.get('elapsed'))
                        if key in seen:
                            continue
                        seen.add(key)
                        owners[data.get('owner') or data.get('action') or '-'] += 1
                        hops.append(step)
    return hops, owners


def load_latency(directories):
    reaction, frame_age, release = [], [], []
    for directory in directories:
        for path in sorted(Path(directory).glob('records-*.jsonl')):
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    if '"reaction_s"' not in line and '"cast_release"' not in line:
                        continue
                    data = json.loads(line).get('data') or {}
                    if data.get('kind') == 'cast':
                        if data.get('reaction_s') is not None:
                            reaction.append(data['reaction_s'])
                        if data.get('frame_age_s') is not None:
                            frame_age.append(data['frame_age_s'])
                    elif data.get('kind') == 'cast_release' and data.get('release_delay_s') is not None:
                        release.append(data['release_delay_s'])
    return reaction, frame_age, release


def _spread(values):
    values = sorted(values)
    pick = lambda q: values[min(len(values)-1, round(q*(len(values)-1)))]
    return f'{len(values)} 次，中位数 {pick(.5)*1000:.0f}ms、p90 {pick(.9)*1000:.0f}ms、最长 {values[-1]*1000:.0f}ms'


def latency_lines(directories):
    reaction, frame_age, release = load_latency(directories)
    if not (reaction or release):
        return []
    lines = ['', '### 出手延迟', '']
    if reaction:
        lines.append(f'- 怪进技能框 → 按下技能键：{_spread(reaction)}')
    if frame_age:
        lines.append(f'- 按键时所用感知帧的帧龄：{_spread(frame_age)}')
    if release:
        lines.append(f'- 框里的怪全没了 → 松开技能键：{_spread(release)}')
    return lines


def category(reason):
    reason = reason or ''
    for words, name in ((('没有进展',), '爬绳没有进展'), (('不动',), '按住方向不动（撞墙/卡住）'),
                        (('击退',), '到达后被击退'), (('落在',), '落错平台'), (('急停',), '急停/超时取消'),
                        (('抓绳', '绳梯'), '抓绳失败'), (('定位',), '定位问题'), (('清怪',), '清怪中出问题')):
        if any(w in reason for w in words):
            return name
    return '其他：' + reason[:20]


def report(directories):
    hops, owners = load(directories)
    if not hops:
        return '\n'.join(['没有移动动作记录（action_result 里没有 motion_steps）'] + latency_lines(directories))
    ok = sum(1 for h in hops if h.get('ok'))
    lines = [f'## 移动动作 {len(hops)} 跳，成功 {ok}/{len(hops)}（{ok/len(hops)*100:.0f}%）', '']
    by_action = defaultdict(list)
    for h in hops:
        by_action[h.get('action')].append(h)
    lines += ['| 动作 | 次数 | 成功率 | 平均耗时 |', '|---|---|---|---|']
    for action, items in sorted(by_action.items(), key=lambda kv: -len(kv[1])):
        good = sum(1 for h in items if h.get('ok'))
        lines.append(f"| {action} | {len(items)} | {good}/{len(items)} | "
                     f"{statistics.mean(h.get('elapsed') or 0. for h in items):.1f}s |")
    failures = Counter(category(h.get('reason')) for h in hops if not h.get('ok'))
    if failures:
        lines += ['', '### 失败原因', '', '| 原因 | 次数 |', '|---|---|']
        lines += [f'| {name} | {n} |' for name, n in failures.most_common()]
    edges = defaultdict(list)
    for h in hops:
        edges[(h.get('from'), h.get('to'), h.get('action'))].append(h)
    lines += ['', '### 每一跳', '', '| 跳 | 次数 | 成功 | 平均耗时 | 最长 | 失败原因 |', '|---|---|---|---|---|---|']
    for (a, b, action), items in sorted(edges.items(), key=lambda kv: (-len(kv[1]), str(kv[0]))):
        good = sum(1 for h in items if h.get('ok'))
        elapsed = [h.get('elapsed') or 0. for h in items]
        reasons = Counter(h.get('reason') for h in items if not h.get('ok'))
        lines.append(f"| P{a}→P{b} {action} | {len(items)} | {good}/{len(items)} | {statistics.mean(elapsed):.1f}s | "
                     f"{max(elapsed):.1f}s | " + '；'.join(f'{r}×{n}' for r, n in reasons.most_common()) + ' |')
    return '\n'.join(lines + latency_lines(directories))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('directories', nargs='+')
    args = parser.parse_args()
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(report(args.directories))


if __name__ == '__main__':
    main()
