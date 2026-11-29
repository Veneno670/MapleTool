"""一次实测跑完后对照验证标准出结果：python scripts/diagnostics/review_run.py [运行目录] [--session=N]

不给目录时用 .runtime/run_logs 里最新的一次。只统计巡逻会话期间（session_start → session_stop），
扣掉测谎（倒计时 → 回到待机）。每项给出 通过 / 不通过 / 跳过（数据不足或无法主动触发），
标准见 docs/reports/2026-11-25_实测验证标准.md。
"""
from __future__ import annotations

import bisect
import json
import math
import re
import statistics as st
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# ---- 合格线（与 2026-11-25_实测验证标准.md 一致）----
STD = {
    'cannot_attack_per_30min': 70,      # 被撞小跳不再松键：原 244 次/31.5 分钟
    'recast_share_max': .18,            # 同一只怪松键后再出手的占比：原 25%
    'revived_max': .05,                 # 确认死亡后又活着出现：原 18%（吸收 bug 前 3%）
    'tele_left_hurt_max': .04,          # 瞬移时 150px 内丢下挨打仍活着的怪：原 11%（吸收 bug 前 2%）
    'kill_coverage_min': .95,           # 记下的击杀 / 发布过确认死亡的轨迹
    'kills_per_min_min': 24.0,          # 上次 24.3，不能更低
    'flower_left_hurt_max': 1,          # 吃完花回站点时丢下残怪：原 7 次
    'walk_spam_max': 0,                 # 走路一步没走就失败、0.5 秒内连续 10 次以上
    'tele_min_gap_s': .61,              # 两次瞬移最短间隔（再快会被游戏吞）
    'tele_true_miss_max': .06,          # 等满确认时间仍没跳变
    'compensate_per_min_max': 2.0,      # 方向键过短补足
    'stuck_max': 0,                     # 「按住不动」告警
    'visual_min': .85,
    'camera_sd_max': 6.0,
    'flower_missed_max': 1,
    'idle_interval_median': (45, 150),  # 平时挪鼠标的间隔中位（配置 [20, 90, 360] 秒）
    'idle_seconds': (.15, 1.5),         # 每次挪鼠标的用时范围
}
LOG_TS = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) ')


def wall_of(line):
    m = LOG_TS.match(line)
    if not m:
        return None
    return time.mktime(time.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')) + int(m.group(2)) / 1000


class Report:
    def __init__(self):
        self.rows = []

    def add(self, group, item, verdict, value, standard=''):
        self.rows.append((group, item, verdict, value, standard))

    def check(self, group, item, ok, value, standard):
        self.add(group, item, '通过' if ok else '不通过', value, standard)

    def show(self):
        width = max(len(r[1]) for r in self.rows) if self.rows else 10
        group = None
        for g, item, verdict, value, standard in self.rows:
            if g != group:
                print(f'\n== {g}')
                group = g
            mark = {'通过': '✅', '不通过': '❌', '跳过': '⏭ ', '记录': '📝'}.get(verdict, '  ')
            print(f'{mark} {item:<{width}}  {value}' + (f'    [标准 {standard}]' if standard else ''))
        c = Counter(r[2] for r in self.rows)
        print(f"\n合计：通过 {c['通过']}，不通过 {c['不通过']}，跳过 {c['跳过']}，仅记录 {c['记录']}")


def load(run: Path):
    records = []
    for path in sorted(run.glob('records-*.jsonl')):
        with path.open(encoding='utf-8') as f:
            for line in f:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    pass
    console = (run / 'console.log').read_text(encoding='utf-8', errors='replace').splitlines()
    return records, console


def windows(records, console):
    """巡逻会话区间（墙钟）与扣除区间（测谎 + F9/失焦暂停）。"""
    sessions, start, pauses, pause_at = [], None, [], None
    for r in records:
        if r['kind'] != 'event':
            continue
        k = r['data'].get('kind')
        if k == 'session_start':
            start = r['wall_time']
        elif k == 'session_stop' and start is not None:
            sessions.append((start, r['wall_time']))
            start = None
        elif k == 'session_pause' and r['data'].get('reason') != 'lie_detector_pause':
            pause_at = r['wall_time']
        elif k == 'session_resume' and pause_at is not None:
            pauses.append((pause_at, r['wall_time']))
            pause_at = None
    if start is not None:
        sessions.append((start, records[-1]['wall_time']))
    if pause_at is not None:
        pauses.append((pause_at, records[-1]['wall_time']))
    lies, begin = [], None
    for line in console:
        if 'IDLE → COUNTDOWN' in line or ('→ ACTIVE' in line and begin is None and '测谎状态' in line):
            begin = wall_of(line)
        elif '→ IDLE' in line and '测谎状态' in line and begin is not None:
            lies.append((begin, wall_of(line) + 1.))
            begin = None
    return sessions, lies, merge(lies + pauses)


def merge(spans):
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def main():
    runs = sorted((ROOT / '.runtime/run_logs').glob('*/'), key=lambda p: p.name)
    args = [a for a in sys.argv[1:] if not a.startswith('--session=')]
    pick = next((int(a.split('=', 1)[1]) for a in sys.argv[1:] if a.startswith('--session=')), None)
    run = Path(args[0]) if args else runs[-1]
    records, console = load(run)
    sessions, lies, skipped = windows(records, console)
    if pick is not None:                # 只看第 N 段巡逻（从 1 数，负数从后数）
        sessions = [sessions[pick - 1 if pick > 0 else pick]]
        a, b = sessions[0]
        lies = [w for w in lies if a <= w[0] <= b]
    inside = lambda w: any(a <= w <= b for a, b in sessions) and not any(a <= w <= b for a, b in skipped)   # noqa: E731
    paused = (sum(b - a for a, b in skipped) - sum(b - a for a, b in lies)) / 60
    minutes = (sum(b - a for a, b in sessions) - sum(b - a for a, b in skipped)) / 60
    rep = Report()
    print(f'运行 {run.name}：巡逻 {len(sessions)} 段，有效 {minutes:.1f} 分钟，测谎 {len(lies)} 次，'
          f'另扣暂停 {paused:.1f} 分钟（F9/失焦）')
    if minutes < 5:
        print('有效时长不足 5 分钟，不出结论')
        return

    # ---- 逐条整理 ----
    frames, events, per = [], [], []
    seq = defaultdict(list)            # track -> [(t, 对外标签, 原始标签, seen_age, x, y, fresh, in_range)]
    off = None
    for r in records:
        d, w = r['data'], r['wall_time']
        if r['kind'] == 'event' and off is None and d.get('timestamp'):
            off = w - d['timestamp']
        if not inside(w):
            continue
        if r['kind'] == 'mob_tracks':
            frames.append((d['timestamp'], d.get('mobs') or [], d.get('pose') or {}))
            for m in d.get('mobs') or []:
                seq[m[0]].append((d['timestamp'], str(m[6]), str(m[15]) if len(m) > 15 else str(m[6]), m[7],
                                  m[2], m[3], bool(m[8]), bool(m[9])))
        elif r['kind'] == 'event':
            events.append(d)
        elif r['kind'] == 'perception':
            per.append(d)
    ev = Counter(e.get('kind') for e in events)
    G = '一、多次施法击杀'

    # 松键与再出手
    reasons = Counter(e.get('reason') for e in events if e.get('kind') == 'cast_release')
    ca = reasons.get('cannot_attack', 0) / minutes * 30
    rep.check(G, '被撞小跳不松键：「不能出手」松键', ca <= STD['cannot_attack_per_30min'],
              f'{ca:.0f} 次/30 分钟（原 232）', f"≤{STD['cannot_attack_per_30min']}")
    rep.add(G, '松键原因分布', '记录', dict(reasons.most_common()))
    casts = [e for e in events if e.get('kind') == 'cast' and e.get('reaction_s') is not None]
    again = [e for e in casts if e.get('since_first_s') is not None]
    share = len(again) / max(1, len(casts))
    rep.check(G, '同一只怪松键后再出手占比', share <= STD['recast_share_max'], f'{share:.0%}（原 25%）',
              f"≤{STD['recast_share_max']:.0%}")
    fresh = [e['reaction_s'] for e in casts if e.get('since_first_s') is None]
    if fresh:
        rep.add(G, '新进框的怪出手反应', '记录', f'中位 {st.median(fresh)*1000:.0f}ms（上次 55ms）')
    # 11-28 出手反应延迟两档：抽到的延迟 vs 实际（实际 = 抽到的 + 循环唤醒误差，应只多十几毫秒）
    for tier in ('sudden', 'expected'):
        rows = sorted((e['reaction_s'], e['react_delay_s']) for e in casts
                      if e.get('react_tier') == tier and e.get('since_first_s') is None)
        if rows:
            real = sorted(r for r, _ in rows)
            plan = sorted(d for _, d in rows)
            late = sorted(r - d for r, d in rows)
            q = lambda v, f: v[min(len(v) - 1, int(len(v) * f))] * 1000    # noqa: E731
            rep.add(G, f"出手反应（{'突然出现' if tier == 'sudden' else '早就看得见'}）", '记录',
                    f'n={len(rows)} 实际 p10 {q(real, .1):.0f} 中位 {q(real, .5):.0f} p90 {q(real, .9):.0f}ms；'
                    f'抽到 中位 {q(plan, .5):.0f}ms；比抽到的晚 中位 {q(late, .5):.0f} p90 {q(late, .9):.0f}ms')

    # 确认死亡
    revived = confirmed = 0
    for s in seq.values():
        i = next((k for k, x in enumerate(s) if x[1].startswith('die')), None)
        if i is None:
            continue
        confirmed += 1
        later = [x[0] for x in s[i:] if not x[1].startswith('die')]
        revived += bool(later) and later[-1] - s[i][0] > 1.2
    r = revived / max(1, confirmed)
    rep.check(G, '确认死亡后又活着出现', r <= STD['revived_max'], f'{revived}/{confirmed} = {r:.1%}（原 18%）',
              f"≤{STD['revived_max']:.0%}")
    kills = {e.get('track_id') for e in events if e.get('kind') == 'estimated_kill'}
    cov = len(kills) / max(1, confirmed)
    rep.check(G, '击杀记录覆盖确认死亡', cov >= STD['kill_coverage_min'], f'{len(kills)}/{confirmed} = {cov:.0%}',
              f"≥{STD['kill_coverage_min']:.0%}")
    kpm = len(kills) / minutes
    rep.check(G, '击杀/分钟', kpm >= STD['kills_per_min_min'], f'{kpm:.1f}（上次 24.3）', f"≥{STD['kills_per_min_min']}")

    # 瞬移丢下挨打仍活着的怪（瞬移按键时刻来自「瞬移记录」）
    tele = []
    for line in console:
        if '瞬移记录 ' in line:
            w = wall_of(line)
            if w is not None and inside(w):
                tele.append(json.loads(line.split('瞬移记录 ', 1)[1]))
    ft = [f[0] for f in frames]

    def frame_at(t):
        i = bisect.bisect_right(ft, t) - 1
        return frames[i] if i >= 0 else None
    left = 0
    for t in tele:
        f = frame_at(t['t'])
        if not f:
            continue
        for m in f[1]:
            if m[2] is None or abs(m[2] - t['x0']) > 150:
                continue
            s = seq[m[0]]
            hurt = any(t['t'] - 2 <= x[0] <= t['t'] and (x[2].startswith('die') or x[1] == 'hit_suspect') for x in s)
            # 用跟踪器状态判活：11-26 起的 YOLO 权重把受击帧标成活体（stand），原始标签判活会把濒死怪算成丢下
            alive_later = any(x[0] > t['t'] + .3 and not x[1].startswith('die') and x[1] != 'hit_suspect'
                              and not x[2].startswith('die') for x in s)
            if hurt and alive_later:
                left += 1
                break
    if tele:
        r = left / len(tele)
        rep.check(G, '瞬移时丢下挨打仍活着的怪', r <= STD['tele_left_hurt_max'], f'{left}/{len(tele)} = {r:.0%}（原 11%）',
                  f"≤{STD['tele_left_hurt_max']:.0%}")
    else:
        rep.add(G, '瞬移时丢下挨打仍活着的怪', '跳过', '没有瞬移记录（旧版本日志）')

    # 吃完花丢下残怪（残怪：按住技能期间在框里、4 秒内、最后原始标签不是死亡）
    holds, cast_t = [], None
    for e in events:
        if e.get('kind') == 'cast':
            cast_t = e.get('cast_time') or e['timestamp']
        elif e.get('kind') == 'cast_release' and cast_t is not None:
            holds.append((cast_t, e['timestamp']))
            cast_t = None
    hs = [h[0] for h in holds]

    def held(t):
        i = bisect.bisect_right(hs, t) - 1
        return i >= 0 and holds[i][0] <= t <= holds[i][1]
    hurt_at, fi, flower_left = {}, 0, 0
    for e in sorted((e for e in events if e.get('kind') == 'anchor_state' and e.get('to') == 'recenter'),
                    key=lambda e: e['timestamp']):
        t = e['timestamp']
        while fi < len(frames) and frames[fi][0] <= t:
            ts, mobs, pose = frames[fi]
            if held(ts):
                for m in mobs:
                    if m[9] and m[8] and not str(m[6]).startswith('die'):
                        hurt_at[m[0]] = ts
            fi += 1
        if e.get('reason') != 'flower_done' or fi == 0:
            continue
        ts, mobs, pose = frames[fi - 1]
        px, py = pose.get('x'), pose.get('feet_y')
        for m in mobs:
            if (m[0] in hurt_at and t - hurt_at[m[0]] <= 4 and m[8] and not str(m[6]).startswith('die')
                    and m[2] is not None and px is not None and abs(m[2] - px) <= 200 and m[3] is not None
                    and py is not None and abs(m[3] - py) <= 40
                    and not (str(m[15]) if len(m) > 15 else '').startswith('die')):
                flower_left += 1
                break
    rep.check(G, '吃完花回站点时丢下残怪', flower_left <= STD['flower_left_hurt_max'], f'{flower_left} 次（原 7）',
              f"≤{STD['flower_left_hurt_max']}")
    rep.add(G, '附近有残怪先不回站点（hurt_stay）', '记录', f"{ev['hurt_stay']} 次")

    # 走路空转
    fails = sorted(e['timestamp'] for e in events if e.get('kind') == 'action_result' and e.get('reason') == 'motion_failed')
    spam = sum(1 for i in range(10, len(fails)) if fails[i] - fails[i - 10] < .5)
    rep.check(G, '走路一步没走就失败的连续空转', spam <= STD['walk_spam_max'], f'{spam} 处（失败共 {len(fails)} 次）',
              f"={STD['walk_spam_max']}")

    # ---- 二、瞬移 ----
    G = '二、瞬移'
    from src.common.config import load_config
    cfg = load_config(ROOT / 'config')
    hz = (cfg['input'].get('humanize') or {}).get('holds_ms') or {}
    if tele:
        gaps = [t['since_prev_s'] for t in tele if t.get('since_prev_s') is not None]
        short = [g for g in gaps if g < 2.]
        rep.check(G, '连续瞬移最短间隔', min(gaps) >= STD['tele_min_gap_s'] if gaps else True,
                  f'{min(gaps):.3f}s' if gaps else '—', f"≥{STD['tele_min_gap_s']}s")
        early = sum(1 for a, b in zip(tele, tele[1:]) if b.get('since_prev_s') is not None
                    and b['since_prev_s'] < a['gap_s'] - .02)
        rep.check(G, '比上一次抽到的随机间隔更早按下', early == 0, f'{early} 次', '=0')
        if len(short) >= 5:
            q = sorted(short)
            rep.add(G, '连续瞬移间隔分布（2 秒内的）', '记录',
                    f'n={len(q)} p10 {q[len(q)//10]:.2f}s 中位 {st.median(q):.2f}s p90 {q[int(len(q)*.9)]:.2f}s')
        for name, key in (('方向键领先瞬移', 'lead_ms'), ('瞬移键按住', 'tap_ms')):
            vals = [t[key] for t in tele if t.get(key) is not None]
            rng = hz.get('teleport_lead' if key == 'lead_ms' else 'teleport')
            if vals and rng:
                bad = sum(1 for v in vals if not rng[0] - .5 <= v <= rng[2] + .5)
                rep.check(G, f'{name}时长在配置范围', bad == 0,
                          f'n={len(vals)} 中位 {st.median(vals):.1f}ms 范围 {min(vals):.1f}~{max(vals):.1f}ms，越界 {bad}',
                          f'{rng[0]}~{rng[2]}ms')
        tap_late = sum(1 for t in tele if t['tap_ms'] >= 120)
        rep.check(G, '瞬移键先于方向键松开（按住 <120ms）', tap_late == 0, f'{tap_late} 次越界', '=0')
        true_miss = sum(1 for t in tele if not t['jumped'] and not t['interrupted'])
        r = true_miss / len(tele)
        rep.check(G, '等满确认时间仍没跳变', r <= STD['tele_true_miss_max'], f'{true_miss}/{len(tele)} = {r:.0%}',
                  f"≤{STD['tele_true_miss_max']:.0%}")
        wrong = sum(1 for t in tele if t['jumped'] and t['x1'] is not None
                    and (t['x1'] - t['x0']) * (1 if t['dir'] == 'right' else -1) <= 0)
        rep.check(G, '跳变方向与方向键一致', wrong == 0, f'{wrong} 次相反', '=0')
    else:
        rep.add(G, '瞬移各项', '跳过', '没有瞬移记录')

    # ---- 三、按键 ----
    G = '三、按键'
    comp = [line for line in console if re.search(r'补足到 [\d.]+ms', line) and wall_of(line) and inside(wall_of(line))]
    rate = len(comp) / minutes
    ms = Counter(re.search(r'只按了 ([\d.]+)ms', line).group(1) for line in comp)
    keys = Counter(re.search(r'方向键 (\w+) 只按了', line).group(1) for line in comp)
    rep.check(G, '方向键过短补足', rate <= STD['compensate_per_min_max'],
              f'{len(comp)} 次（{rate:.2f}/分钟）；按了多久 {dict(ms.most_common(4))}；键 {dict(keys)}',
              f"≤{STD['compensate_per_min_max']}/分钟")
    stuck = sum(1 for line in console if '按住不动' in line and wall_of(line) and inside(wall_of(line)))
    rep.check(G, '卡键告警（按住不动）', stuck <= STD['stuck_max'], f'{stuck} 次', f"={STD['stuck_max']}")
    stats = [line for line in console if '按键统计（本次运行）' in line]
    rep.add(G, '收工按键统计', '记录' if stats else '跳过', stats[-1].split('：', 1)[1] if stats else '没有（工具没正常关闭）')
    holds_line = [line for line in console if '点按时长统计' in line]
    if holds_line:
        summary = json.loads(holds_line[-1].split('：', 1)[1])
        for name, v in sorted(summary.items()):
            lo, med, hi = v['config']
            ok = lo - .5 <= v['min'] and v['max'] <= hi + .5 and abs(v['p50'] - med) <= max(5., .2 * med)
            rep.check(G, f'点按时长：{name}', ok, f"n={v['n']} 中位 {v['p50']} 范围 {v['min']}~{v['max']}",
                      f'{lo}~{hi}，中位≈{med}')
    else:
        rep.add(G, '点按时长分布', '跳过', '收工时才输出：实测完请正常关闭工具')

    # ---- 四、鼠标（平时移动） ----
    G = '四、鼠标'
    moves = []
    for line in console:
        if '鼠标移动记录 ' in line:
            w = wall_of(line)
            if w is not None and any(a <= w <= b for a, b in sessions):
                moves.append((w, json.loads(line.split('鼠标移动记录 ', 1)[1])))
    idle = [(w, m) for w, m in moves if m['why'] == '平时']
    if len(idle) >= 3:
        ws = [w for w, _ in idle]
        iv = [b - a for a, b in zip(ws, ws[1:])]
        lo, hi = STD['idle_interval_median']
        rep.check(G, '平时挪鼠标的间隔', lo <= st.median(iv) <= hi,
                  f'{len(idle)} 次，间隔中位 {st.median(iv):.0f}s（{min(iv):.0f}~{max(iv):.0f}s）', f'中位 {lo}~{hi}s')
        secs = [m['seconds'] for _, m in idle if m['ok'] and not m['jumped']]
        lo, hi = STD['idle_seconds']
        bad = sum(1 for s in secs if not lo <= s <= hi)
        rep.check(G, '每次挪动用时', bad == 0 if secs else False,
                  f'中位 {st.median(secs):.2f}s，范围 {min(secs):.2f}~{max(secs):.2f}s' if secs else '—', f'{lo}~{hi}s')
        dist = [m['dist'] for _, m in idle if m.get('dist')]
        if dist:
            rep.add(G, '每次挪动距离', '记录', f'中位 {st.median(dist):.0f}px，{min(dist):.0f}~{max(dist):.0f}px')
        cancelled = sum(1 for _, m in idle if not m['ok'])
        rep.add(G, '被打断（开始打怪/测谎/失焦）', '记录', f'{cancelled} 次')
    else:
        rep.add(G, '平时挪鼠标', '跳过', f'只有 {len(idle)} 次记录（需要 ≥3）')
    jumps = sum(1 for _, m in moves if m['jumped'])
    rep.check(G, '光标位置未知、直接放过去', jumps <= 1, f'{jumps} 次', '≤1（位置已存盘，应为 0）')
    region = [float(v) for v in (cfg['anticheat'].get('idle_mouse') or {}).get('region', (300, 140, 1300, 620))]
    origin = None
    for line in console:
        m = re.search(r'精修客户区：\(\d+, \d+\) → \((\d+), (\d+)\)', line)
        if m:
            origin = (int(m.group(1)), int(m.group(2)))
    if idle and origin:
        out = sum(1 for _, m in idle if not (region[0] - 1 <= m['end'][0] - origin[0] <= region[2] + 1
                                               and region[1] - 1 <= m['end'][1] - origin[1] <= region[3] + 1))
        rep.check(G, '落点在设定范围内', out == 0, f'{out} 次越界', f'客户区 {region}')
    stage = [m for _, m in moves if m['why'] == '测谎预告']
    rep.add(G, '测谎预告时预先挪鼠标', '跳过' if not stage else '记录',
            '无法主动触发，碰上再看' if not stage else f'{len(stage)} 次：' + str([(m['dist'], m['seconds'], m['ok']) for m in stage]))

    # ---- 五、其他清单项 ----
    G = '五、其他'
    vis = sum(1 for d in per if (d.get('published') or {}).get('visual'))
    rep.check(G, '视觉定位占比', vis / max(1, len(per)) >= STD['visual_min'], f'{vis/max(1, len(per)):.1%}',
              f"≥{STD['visual_min']:.0%}")
    cam = [(d.get('self') or {}).get('world_camera')[0] - (d.get('pose') or {}).get('raw')[0] for d in per
           if (d.get('self') or {}).get('world_camera') and (d.get('pose') or {}).get('raw')]
    if len(cam) > 50:
        rep.check(G, '镜头坐标偏差稳定', st.pstdev(cam) <= STD['camera_sd_max'],
                  f'中位 {st.median(cam):+.1f}px，标准差 {st.pstdev(cam):.1f}px', f"标准差 ≤{STD['camera_sd_max']}")
    rets = Counter((e.get('returned'), e.get('end_reason')) for e in events if e.get('kind') == 'return_episode')
    failed = sum(v for (ok, why), v in rets.items() if not ok and why != 'user_stop')
    rep.check(G, '掉台回位', failed == 0, f'{dict(rets)}', '除用户停止外全部成功')
    rep.add(G, '掉到合并小台阶', '记录', f"{ev['merged_step_drop']} 次")
    rep.check(G, '吃花错过', ev['flower_missed'] <= STD['flower_missed_max'], f"吃到 {ev['flower_got']}，错过 {ev['flower_missed']}",
              f"≤{STD['flower_missed_max']}")
    # 暂停事件本身落在扣除区间的起点，events 里已被滤掉：直接按巡逻段从原始记录数
    pauses = Counter(r['data'].get('reason') for r in records if r['kind'] == 'event'
                     and r['data'].get('kind') == 'session_pause'
                     and any(a <= r['wall_time'] <= b for a, b in sessions))
    rep.add(G, '失焦暂停（切显示器等）', '记录', dict(pauses) or '无')
    rep.add(G, '测谎', '跳过' if not lies else '记录', '无法主动触发' if not lies else f'{len(lies)} 次，需单独看鼠标轨迹')
    rep.show()


if __name__ == '__main__':
    main()
