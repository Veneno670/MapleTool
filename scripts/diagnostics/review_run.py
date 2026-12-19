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
    'tele_true_miss_max': .06,          # 等满确认时间仍没跳变（只算不在后摇中按的）；后摇中按的被游戏吞得多、波动大（11-26：4%~27%），只记录
    'compensate_per_min_max': 2.0,      # 方向键过短补足
    'stuck_max': 0,                     # 「按住不动」告警
    'camera_sd_max': 6.0,
    'flower_missed_max': 1,
    'idle_interval_median': (45, 150),  # 平时挪鼠标的间隔中位（配置 [20, 90, 360] 秒）
    'idle_seconds': (.15, 1.5),         # 每次挪鼠标的用时范围
}
from src.common.session_review import (console_lines, coverage, wall_of)
from src.review.archive import Archive
from src.review.quality import analyze, VisualEvidence


class Report:
    def __init__(self):
        self.rows = []

    def add(self, group, item, verdict, value, standard=''):
        self.rows.append((group, item, verdict, value, standard))

    def check(self, group, item, ok, value, standard, *, evidence=True, missing='样本不足'):
        if not evidence:
            self.add(group, item, '跳过', missing)
            return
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


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', nargs='?', type=Path)
    parser.add_argument('--session', type=int)
    parser.add_argument('--quality', action='store_true', help='输出与诊断页相同的 JSON 复盘')
    args = parser.parse_args()
    run = args.directory or max((ROOT / '.runtime/run_logs').glob('*/'), default=None)
    if run is None or not run.is_dir():
        parser.error('没有运行目录')
    archive = Archive(run)
    segments = archive.sessions
    if not segments:
        print('[]' if args.quality else '没有巡逻会话')
        return
    pick = args.session
    if pick is not None:
        if not pick or abs(pick) > len(segments):
            parser.error(f'会话编号无效，共 {len(segments)} 段')
        segments = [segments[pick-1 if pick > 0 else pick]]
    # Track IDs and action state can reset at session boundaries.
    if args.quality:
        print(json.dumps([analyze(archive, s) for s in segments], ensure_ascii=False, indent=2))
        return
    if archive.issues:
        print('记录不完整，不出结论', '、'.join(archive.issues))
        return
    console = list(console_lines(run))
    for segment in segments:
        print(f'第 {archive.sessions.index(segment)+1} 段')
        review(run, archive.rows(segment.start, segment.end, session=segment), console, segment,
               archive.sample_hz)


def review(run, records, console, segment, sample_hz=None):
    sessions = [(segment.start, segment.end)]
    lies = segment.detector
    inside = segment.contains
    paused = (sum(b-a for a, b in segment.pauses) - sum(b-a for a, b in lies)) / 60
    minutes = segment.active / 60
    rep = Report()
    print(f'运行 {run.name}：巡逻 {len(sessions)} 段，有效 {minutes:.1f} 分钟，测谎 {len(lies)} 次，'
          f'另扣暂停 {paused:.1f} 分钟（F9/失焦）')
    if segment.issues:
        print('记录不完整，不出结论', '、'.join(segment.issues))
        return
    if minutes < 5:
        print('有效时长不足 5 分钟，不出结论')
        return

    # ---- 逐条整理 ----
    frames, events, cam = [], [], []
    visual_evidence = VisualEvidence(segment, sample_hz)
    pauses = Counter()
    seq = defaultdict(list)            # track -> [(t, 对外标签, 原始标签, seen_age, x, y, fresh, in_range)]
    off = None
    for r in records:
        d, w = r['data'], r['wall_time']
        if r['kind'] == 'event' and off is None and d.get('timestamp'):
            off = w - d['timestamp']
        if r['kind'] == 'event' and d.get('kind') == 'session_pause':
            pauses[d.get('reason')] += 1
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
            visual_evidence.add(w, d)
            camera = (d.get('self') or {}).get('world_camera')
            raw = (d.get('pose') or {}).get('raw')
            if camera and raw:
                cam.append(camera[0]-raw[0])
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
              f"≤{STD['recast_share_max']:.0%}", evidence=casts)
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
    revived, confirmed = 0, set()
    for track, s in seq.items():
        i = next((k for k, x in enumerate(s) if x[1].startswith('die')), None)
        if i is None:
            continue
        confirmed.add(track)
        later = [x[0] for x in s[i:] if not x[1].startswith('die')]
        revived += bool(later) and later[-1] - s[i][0] > 1.2
    kills = {e['track_id'] for e in events if e.get('kind') == 'estimated_kill'
             and e.get('track_id') is not None}
    cov = coverage(kills, confirmed)
    if cov is None:
        for title in ('确认死亡后又活着出现', '击杀记录覆盖确认死亡'):
            rep.add(G, title, '跳过', '未采集轨迹' if not frames else '没有确认死亡样本')
    else:
        r = revived / len(confirmed)
        rep.check(G, '确认死亡后又活着出现', r <= STD['revived_max'],
                  f'{revived}/{len(confirmed)} = {r:.1%}', f"≤{STD['revived_max']:.0%}")
        rep.check(G, '击杀记录覆盖确认死亡', cov >= STD['kill_coverage_min'],
                  f'{len(kills & confirmed)}/{len(confirmed)} = {cov:.0%}', f"≥{STD['kill_coverage_min']:.0%}")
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
                  f"≤{STD['tele_left_hurt_max']:.0%}", evidence=frames)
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
              f"≤{STD['flower_left_hurt_max']}", evidence=frames and ev['flower_got'])
    rep.add(G, '附近有残怪先不回站点（hurt_stay）', '记录', f"{ev['hurt_stay']} 次")

    # 走路空转
    fails = sorted(e['timestamp'] for e in events if e.get('kind') == 'action_result' and e.get('reason') == 'motion_failed')
    spam = sum(1 for i in range(10, len(fails)) if fails[i] - fails[i - 10] < .5)
    rep.check(G, '走路一步没走就失败的连续空转', spam <= STD['walk_spam_max'], f'{spam} 处（失败共 {len(fails)} 次）',
              f"={STD['walk_spam_max']}")
    # 动作结果三类（11-28）：追到怪停步出手等主动中断 ok 也是 false，别当成移动失败
    from src.combat.action_result import action_outcome
    outcomes = Counter(e.get('outcome') or action_outcome(e) for e in events if e.get('kind') == 'action_result'
                       and not e.get('after_stop'))
    failed = Counter(e.get('reason') for e in events if e.get('kind') == 'action_result' and not e.get('after_stop')
                     and (e.get('outcome') or action_outcome(e)) == 'failed')
    rep.add(G, '动作结果：完成 / 主动中断 / 真失败', '记录',
            f"{outcomes['done']} / {outcomes['interrupted']} / {outcomes['failed']}"
            + (f"（真失败：{'、'.join(f'{r} {n}' for r, n in failed.most_common(4))}）" if failed else ''))

    # ---- 二、瞬移 ----
    G = '二、瞬移'
    from src.common.config import load_config
    cfg = json.loads((run / 'manifest.json').read_text(encoding='utf8')).get('config') or load_config(ROOT / 'config')
    hz = (cfg['input'].get('humanize') or {}).get('holds_ms') or {}
    if tele:
        gaps = [t['since_prev_s'] for t in tele if t.get('since_prev_s') is not None]
        short = [g for g in gaps if g < 2.]
        rep.check(G, '连续瞬移最短间隔', min(gaps) >= STD['tele_min_gap_s'] if gaps else True,
                  f'{min(gaps):.3f}s' if gaps else '—', f"≥{STD['tele_min_gap_s']}s", evidence=gaps)
        early = sum(1 for a, b in zip(tele, tele[1:]) if b.get('since_prev_s') is not None
                    and b['since_prev_s'] < a['gap_s'] - .02)
        rep.check(G, '比上一次抽到的随机间隔更早按下', early == 0, f'{early} 次', '=0')
        if len(short) >= 5:
            q = sorted(short)
            rep.add(G, '连续瞬移间隔分布（2 秒内的）', '记录',
                    f'n={len(q)} p10 {q[len(q)//10]:.2f}s 中位 {st.median(q):.2f}s p90 {q[int(len(q)*.9)]:.2f}s')
        rev_tele = [t for t in tele if t.get('reverse') is True]
        same_tele = [t for t in tele if t.get('reverse') is not True]
        if rev_tele and hz.get('teleport_reverse_lead'):
            for label, grp, cfg_key in (('方向键领先瞬移（同向）', same_tele, 'teleport_lead'),
                                        ('方向键领先瞬移（反向）', rev_tele, 'teleport_reverse_lead')):
                vals = [t['lead_ms'] for t in grp if t.get('lead_ms') is not None]
                rng = hz.get(cfg_key)
                if vals and rng:
                    bad = sum(1 for v in vals if not rng[0] - .5 <= v <= rng[2] + .5)
                    rep.check(G, f'{label}时长在配置范围', bad == 0,
                              f'n={len(vals)} 中位 {st.median(vals):.1f}ms 范围 {min(vals):.1f}~{max(vals):.1f}ms，越界 {bad}',
                              f'{rng[0]}~{rng[2]}ms')
        else:
            vals = [t['lead_ms'] for t in tele if t.get('lead_ms') is not None]
            rng = hz.get('teleport_lead')
            if vals and rng:
                bad = sum(1 for v in vals if not rng[0] - .5 <= v <= rng[2] + .5)
                rep.check(G, '方向键领先瞬移时长在配置范围', bad == 0,
                          f'n={len(vals)} 中位 {st.median(vals):.1f}ms 范围 {min(vals):.1f}~{max(vals):.1f}ms，越界 {bad}',
                          f'{rng[0]}~{rng[2]}ms')
        vals = [t['tap_ms'] for t in tele if t.get('tap_ms') is not None]
        rng = hz.get('teleport')
        if vals and rng:
            bad = sum(1 for v in vals if not rng[0] - .5 <= v <= rng[2] + .5)
            rep.check(G, '瞬移键按住时长在配置范围', bad == 0,
                      f'n={len(vals)} 中位 {st.median(vals):.1f}ms 范围 {min(vals):.1f}~{max(vals):.1f}ms，越界 {bad}',
                      f'{rng[0]}~{rng[2]}ms')
        tap_late = sum(1 for t in tele if t['tap_ms'] >= 120)
        rep.check(G, '瞬移键先于方向键松开（按住 <120ms）', tap_late == 0, f'{tap_late} 次越界', '=0')
        def true_miss(group):
            n = sum(1 for t in group if not t['jumped'] and not t['interrupted'])
            return n, n / max(1, len(group))
        calm = [t for t in tele if not t.get('in_recovery')]
        busy = [t for t in tele if t.get('in_recovery')]
        n, r = true_miss(calm)
        rep.check(G, '等满确认时间仍没跳变（不在后摇中按）', r <= STD['tele_true_miss_max'],
                  f'{n}/{len(calm)} = {r:.1%}', f"≤{STD['tele_true_miss_max']:.0%}", evidence=calm)
        n, r = true_miss(busy)
        total, rt = true_miss(tele)
        rep.add(G, '等满确认时间仍没跳变（后摇中按，取消后摇）', '记录',
                f'{n}/{len(busy)} = {r:.1%}；合计 {total}/{len(tele)} = {rt:.1%}')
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
    rate, passed, detail = visual_evidence.result()
    rep.check(G, '视觉定位占比', passed, f'{rate:.1%}' if rate is not None else '—',
              detail, evidence=passed is not None, missing=detail)
    if len(cam) > 50:
        rep.check(G, '镜头坐标偏差稳定', st.pstdev(cam) <= STD['camera_sd_max'],
                  f'中位 {st.median(cam):+.1f}px，标准差 {st.pstdev(cam):.1f}px', f"标准差 ≤{STD['camera_sd_max']}")
    rets = Counter((e.get('returned'), e.get('end_reason')) for e in events if e.get('kind') == 'return_episode')
    failed = sum(v for (ok, why), v in rets.items() if not ok and why != 'user_stop')
    rep.check(G, '掉台回位', failed == 0, f'{dict(rets)}', '除用户停止外全部成功', evidence=rets)
    rep.add(G, '掉到合并小台阶', '记录', f"{ev['merged_step_drop']} 次")
    rep.check(G, '吃花错过', ev['flower_missed'] <= STD['flower_missed_max'], f"吃到 {ev['flower_got']}，错过 {ev['flower_missed']}",
              f"≤{STD['flower_missed_max']}", evidence=ev['flower_got'] or ev['flower_missed'])
    # 暂停事件本身落在扣除区间的起点，events 里已被滤掉：直接按巡逻段从原始记录数
    rep.add(G, '失焦暂停（切显示器等）', '记录', dict(pauses) or '无')
    rep.add(G, '测谎', '跳过' if not lies else '记录', '无法主动触发' if not lies else f'{len(lies)} 次，需单独看鼠标轨迹')
    review_11_26(rep, run, console, sessions, lies, cfg, comp)
    review_12_04(rep, events, console, sessions, idle, off)
    rep.show()


def review_12_04(rep, events, console, sessions, idle, off):
    """12-04 拟人化专项巡检：防 0ms 瞬断/超短微按、空怪松键延迟、30ms 停步尖峰、防三只手、节律微停顿、测谎恢复抖动。"""
    G = '七、拟人化专项（12-04）'
    rels = [e for e in events if e.get('kind') == 'cast_release']
    holds = [e['held_s'] for e in rels if e.get('held_s') is not None]
    if holds:
        short = sum(1 for h in holds if h < 0.06)
        r = short / len(holds)
        rep.check(G, '攻击键超短按住（<60ms）', r <= 0.005, f'{short}/{len(holds)} = {r:.2%}（原 1.62%）', '≤0.5%')
    # release -> next_cast < 50ms
    rc_gaps, last_rel = [], None
    for e in events:
        if e.get('kind') == 'cast_release':
            last_rel = e['timestamp']
        elif e.get('kind') == 'cast' and last_rel is not None:
            g = e['timestamp'] - last_rel
            if 0 <= g < 2.0:
                rc_gaps.append(g)
            last_rel = None
    if rc_gaps:
        fast = sum(1 for g in rc_gaps if g < 0.05)
        r = fast / len(rc_gaps)
        rep.check(G, '松攻击键后瞬断重按（<50ms）', r <= 0.005, f'{fast}/{len(rc_gaps)} = {r:.2%}（原 5.3%）', '≤0.5%')
    # 空怪松键反应延迟
    rd = [e['release_delay_s'] * 1000 for e in rels if e.get('release_delay_s') is not None]
    if rd:
        med = st.median(rd)
        rep.check(G, '空怪松键反应延迟（工具侧）', 130 <= med <= 240,
                  f'n={len(rd)} 中位 {med:.0f}ms（原 29ms，游戏侧约 +40ms）', '中位 130~240ms')
    # walk_end -> cast 30-35ms 尖峰
    wc, last_we = [], None
    for e in events:
        if e.get('kind') == 'action_timing':
            we = (e.get('stages') or {}).get('walk_end')
            if we is not None:
                last_we = we
        elif e.get('kind') == 'cast' and last_we is not None:
            g = ((e.get('cast_time') or e['timestamp']) - last_we) * 1000
            if 0 <= g < 500:
                wc.append(g)
            last_we = None
    if wc:
        spike = sum(1 for g in wc if 30.0 <= g < 35.0)
        r = spike / len(wc)
        rep.check(G, '停步出手 30~35ms 单桶集中度', r <= 0.25,
                  f'{spike}/{len(wc)} = {r:.1%}（原 54.9%），中位 {st.median(wc):.1f}ms', '≤25%')
    # 平时挪鼠标与方向键行走重叠（防三只手）：优先用鼠标记录自带的单调时钟 t，旧日志用最近瞬移记录对齐，防系统校时跳表误报
    if idle and (off is not None or any(m.get('t') is not None for _, m in idle)):
        walks = []
        for e in events:
            if e.get('kind') == 'action_timing':
                s = e.get('stages') or {}
                if 'walk_start' in s and 'walk_end' in s:
                    walks.append((s['walk_start'], s['walk_end']))
        anchors = []
        for line in console:
            if '瞬移记录 ' in line:
                tw = wall_of(line)
                if tw is not None and any(a - 60 <= tw <= b + 60 for a, b in sessions):
                    tt = json.loads(line.split('瞬移记录 ', 1)[1]).get('t')
                    if isinstance(tt, (int, float)):
                        anchors.append((tw, tw - float(tt)))
        ov = 0
        for w, m in idle:
            if isinstance(m.get('t'), (int, float)):
                mt = float(m['t'])
            elif anchors:
                _, local_off = min(anchors, key=lambda item: abs(item[0] - w))
                mt = w - local_off
            else:
                mt = w - off
            a, b = mt - m.get('seconds', 0.0), mt
            if any(wa <= b and wb >= a for wa, wb in walks):
                ov += 1
        rep.check(G, '平时挪鼠标与方向键行走重叠（防三只手）', ov == 0,
                  f'{ov}/{len(idle)} = {ov/len(idle):.1%}（原 31.2%）', '=0')
    # 节律漂移与安全间隙微停顿
    drifts = [e for e in events if e.get('kind') == 'rhythm_drift']
    breaks = [e for e in events if e.get('kind') == 'micro_break_end']
    rep.add(G, '长时节律漂移与微停顿', '记录',
            f'漂移 {len(drifts)} 次，微停顿 {len(breaks)} 次（累计 {sum(e.get("actual_s", 0) for e in breaks):.0f}s）')
    # 测谎确认后恢复巡逻间隔
    in_run = lambda w: w is not None and any(a - 60 <= w <= b + 60 for a, b in sessions)   # noqa: E731
    conf_res, t_conf = [], None
    for line in console:
        w = wall_of(line)
        if not in_run(w):
            continue
        if '测谎通过弹窗：confirmed' in line:
            t_conf = w
        elif '测谎结束，继续原巡逻会话' in line and t_conf is not None:
            conf_res.append(round(w - t_conf, 3))
            t_conf = None
    if conf_res:
        rep.add(G, '测谎确认→恢复巡逻间隔', '记录', f'{conf_res}s（原全部固定 0.60s）')


def review_11_26(rep, run, console, sessions, lies, cfg, comp):
    """11-26 这一批：相对坐标鼠标（固件 3）、光标核对、测谎开局贝塞尔滑行、测谎精确节奏、方向键补足随机。"""
    G = '六、本轮新增'
    in_run = lambda w: w is not None and any(a - 60 <= w <= b + 60 for a, b in sessions)   # noqa: E731

    # 固件与鼠标模式（兼容固件 3/4+ 相对鼠标）
    conn = [line for line in console if 'ESP32 硬件输入已连接' in line]
    if conn:
        last = conn[-1]
        m_fw = re.search(r'固件\s*(\d+)', last)
        fw_ok = bool(m_fw and int(m_fw.group(1)) >= 3 and '相对' in last and '鼠标' in last)
        rep.check(G, 'ESP32 固件 ≥3、相对鼠标', fw_ok,
                  last.split('已连接：', 1)[1].strip(), '固件 ≥3，相对鼠标')
    else:
        rep.add(G, 'ESP32 固件版本', '跳过', '日志里没有连接记录')
    fails = [line for line in console if 'USB 报告发送失败' in line]
    rep.check(G, 'ESP32 USB 报告发送失败', not fails, f'{len(fails)} 条告警', '=0')

    # 光标核对
    checks = []
    for line in console:
        if '光标核对 ' in line and in_run(wall_of(line)):
            checks.append(json.loads(line.split('光标核对 ', 1)[1]))
    for why in ('平时',):
        group = [c for c in checks if c['why'] == why]
        if not group:
            rep.add(G, f'光标核对（{why}）', '跳过', '没有记录' + ('（双机才有）' if why == '平时' else '（碰上测谎才有）'))
            continue
        seen = [c for c in group if c['seen'] is not None]
        drift = sorted(c['drift'] for c in seen if c['drift'] is not None)
        fixed = sum(1 for c in group if c['corrected'])
        kinds = Counter(c['kind'] for c in seen)
        full = sum(1 for c in seen if c.get('where') == 'full')
        unstable = sum(1 for c in group if c.get('stable') is False)
        value = (f'{len(group)} 次，找到 {len(seen)}（{len(seen) / len(group):.0%}，其中整屏找到 {full}），'
                 f'种类 {dict(kinds)}；'
                 + (f'偏差中位 {st.median(drift):.1f}px p90 {drift[int(len(drift) * .9)]:.1f}px 最大 {drift[-1]:.1f}px；'
                    if drift else '') + f'纠正 {fixed} 次，两帧对不上没纠正 {unstable} 次')
        # 11-27 起：被人挪过后整屏找回来是正常的，纠正次数不再卡；看找到率和附近找到时的偏差
        near = sorted(c['drift'] for c in seen if c.get('where') != 'full' and c['drift'] is not None)
        ok = len(seen) >= .7 * len(group) and (not near or near[int(len(near) * .9)] <= 5)
        rep.check(G, f'光标核对（{why}）', ok, value, '找到 ≥70%，附近找到时偏差 p90 ≤5px')
    for why in ('测谎预告', '恢复后', '测谎开局'):
        group = [c for c in checks if c['why'] == why]
        if group:
            seen = [c for c in group if c['seen'] is not None]
            rep.add(G, f'光标核对（{why}）', '记录',
                    f'{len(group)} 次，找到 {len(seen)}，纠正 {sum(1 for c in group if c["corrected"])}'
                    + (f'；准星离记的位置 {[c["drift"] for c in seen]}px（准星偏移各局不同，>80px 才纠正）'
                       if why == '测谎开局' and seen else ''))
    homes = [json.loads(line.split('光标归位 ', 1)[1]) for line in console
             if '光标归位 ' in line and in_run(wall_of(line))]
    rep.add(G, '光标归位（整屏找不到时推到左上角）', '记录',
            f'{len(homes)} 次：' + '；'.join(f'{h["why"]} {h["seconds"]}s{"" if h["ok"] else "（中途停）"}'
                                           for h in homes[:8]) if homes else '0 次')

    # 测谎：通过、反应延迟、预告就位、帧率
    if not lies:
        rep.add(G, '测谎各项', '跳过', '这次没碰上测谎')
    else:
        passed = sum(1 for line in console if '测谎通过弹窗：confirmed' in line and in_run(wall_of(line)))
        rep.check(G, '测谎通过', passed >= len(lies), f'{passed}/{len(lies)}', '全部通过')
        react = [int(m.group(1)) for line in console if in_run(wall_of(line))
                 for m in [re.search(r'测谎小游戏开始，(\d+)ms 后鼠标自动跟随', line)] if m]
        rep.add(G, '开局反应延迟', '记录', f'{react} ms' if react else '没有记录')
        stage_ok = sum(1 for line in console if '测谎预告：鼠标已挪到' in line and in_run(wall_of(line)))
        stage_skip = [line.split('测谎预告：', 1)[1] for line in console
                      if '测谎预告：没有挪鼠标' in line and in_run(wall_of(line))]
        rep.add(G, '预告期间预先挪鼠标', '记录', f'挪了 {stage_ok} 次' + (f'；没挪 {stage_skip}' if stage_skip else ''))
        fps = []
        for line in console:
            m = re.search(r'测谎线程分段（小游戏中）：(\d+) 帧 / ([\d.]+)s = ([\d.]+) 帧/秒.*识别 (\[[^\]]*\]).*'
                          r'新帧被节流丢掉 (\d+) 次', line)
            if m and in_run(wall_of(line)):
                fps.append((float(m.group(3)), m.group(4), int(m.group(5))))
        if fps:
            rep.check(G, '测谎帧率', min(f for f, _, _ in fps) >= 45,
                      '；'.join(f'{f:.1f} 帧/秒（识别 p50/p90 {u} ms，节流丢 {t}）' for f, u, t in fps),
                      '≥45（双机原 33~36，11-29 精确节奏 51~53）')
        else:
            rep.add(G, '测谎帧率', '跳过', '没有「测谎线程分段」记录（旧版本或测谎没进入小游戏）')
        sm_cfg = ((cfg.get('anticheat') or {}).get('mouse_smoothing') or {})
        human_habit = (sm_cfg.get('enabled', True)
                       and str(sm_cfg.get('mode', 'clean_follow')).lower() == 'clean_follow'
                       and bool(sm_cfg.get('human_habit', True)))
        traces = lie_traces(run, sessions)
        if traces:
            in_label = '45px 内' if human_habit else '15px 内'
            rep.add(G, '开局贴上目标 / 1 秒后跟随', '记录', '；'.join(
                f'{name}：起点离目标 {d0:.0f}px，{reach}，1 秒后偏差 p50 {p50:.1f}px p90 {p90:.1f}px、'
                f'{in_label} {(in45 if human_habit else in15):.0%}'
                for name, d0, reach, p50, p90, in15, in45 in traces))
        else:
            rep.add(G, '开局贴上目标 / 1 秒后跟随', '跳过', '没找到这次运行的测谎鼠标记录')
        # 录像里实际的准星（11-27）：相对鼠标是否 1:1、光标是否真的跟上图形
        try:
            vids = lie_video_check(sessions)
        except Exception as exc:                       # 录像核对出错不影响其他项
            vids = []
            rep.add(G, '录像核对：实际准星', '跳过', f'出错：{exc}')
        if vids:
            rep.check(G, '录像核对：准星随发出位置移动（相对鼠标有没有丢位移）', all(v['resid_p90'] <= 6 for v in vids),
                      '；'.join(f"{v['name']}：n={v['n']} 残差 p50 {v['resid_p50']:.1f}px p90 {v['resid_p90']:.1f}px"
                               for v in vids),
                      '去掉固定偏移后 p90 ≤6px（11-26 绝对坐标三局 p90 3.3~5.9）')
            rep.add(G, '录像核对：准星相对光标的固定偏移', '记录',
                    '；'.join(f"{v['name']}：{v['offset']}" for v in vids) + '（11-26：两局约 (-30,-30)、一局约 (0,0)）')
            if human_habit:
                # 12-03 起启用真人手玩习惯层（短微停 + 速度脉冲），偏差刻意放宽贴近真人（真人 p50 ~24px、p90 ~51px）
                ok = all(v['adj_p50'] <= 25 and v['adj_p90'] <= 45 and v['adj_in45'] >= .90 for v in vids)
                detail = '；'.join(
                    f"{v['name']}：p50 {v['adj_p50']:.1f}px p90 {v['adj_p90']:.1f}px 最大 {v['adj_max']:.0f}px，"
                    f"45px 内 {v['adj_in45']:.0%}（准星直接离图形 p50 {v['raw_p50']:.0f} p90 {v['raw_p90']:.0f}）"
                    for v in vids)
                std = '真人手感模式：去掉准星固定偏移后 p50 ≤25px、p90 ≤45px、45px 内 ≥90%'
            else:
                ok = all(v['adj_p90'] <= 12 and v['adj_in15'] >= .95 for v in vids)
                detail = '；'.join(
                    f"{v['name']}：p50 {v['adj_p50']:.1f}px p90 {v['adj_p90']:.1f}px 最大 {v['adj_max']:.0f}px，"
                    f"15px 内 {v['adj_in15']:.0%}（准星直接离图形 p50 {v['raw_p50']:.0f} p90 {v['raw_p90']:.0f}）"
                    for v in vids)
                std = '去掉准星固定偏移后 p90 ≤12px，15px 内 ≥95%'
            rep.check(G, '录像核对：光标离图形（跟不跟得上）', ok, detail, std)

    # 方向键补足：补到的时长应是随机的（原来全是 30ms）
    to = [float(m.group(1)) for line in comp for m in [re.search(r'补足到 ([\d.]+)ms', line)] if m]
    rng = ((cfg['input'].get('humanize') or {}).get('holds_ms') or {}).get('min_direction')
    if len(to) >= 5 and rng:
        rep.check(G, '方向键补足到的时长随机', len(set(to)) >= 3 and rng[0] - .5 <= min(to) and max(to) <= rng[2] + .5,
                  f'n={len(to)} 中位 {st.median(to):.0f}ms 范围 {min(to):.0f}~{max(to):.0f}ms，{len(set(to))} 种',
                  f'{rng[0]}~{rng[2]}ms，不全是同一个值')
    else:
        rep.add(G, '方向键补足到的时长', '跳过', f'只有 {len(to)} 次补足（需要 ≥5）')


def lie_traces(run, sessions):
    """这次运行时间段内的测谎鼠标记录：起点离目标、多久贴上（15px 内）、1 秒后的跟随偏差。"""
    out = []
    lo, hi = min(a for a, _ in sessions) - 60, max(b for _, b in sessions) + 60
    for path in sorted((ROOT / '.runtime/recordings/lie-mouse').glob('*.jsonl')):
        try:
            started = time.mktime(time.strptime(path.stem[:15], '%Y%m%d-%H%M%S'))
        except ValueError:
            continue
        if not lo <= started <= hi:
            continue
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()[1:] if line.strip()]
        rows = [r for r in rows if r.get('screen') and r.get('smoothed')]
        if len(rows) < 20:
            continue
        ox = rows[0]['screen'][0] - rows[0]['smoothed'][0]
        oy = rows[0]['screen'][1] - rows[0]['smoothed'][1]
        dev = [(r['t'], math.dist(r['screen'], (r['target'][0] + ox, r['target'][1] + oy))) for r in rows]
        t0 = dev[0][0]
        start = rows[0].get('cursor')
        d0 = math.dist(start, (rows[0]['target'][0] + ox, rows[0]['target'][1] + oy)) if start else dev[0][1]
        reach = next((t - t0 for t, d in dev if d < 15), None)
        later = sorted(d for t, d in dev if t - t0 > 1.0)
        if not later:
            continue
        out.append((path.stem[9:15], d0, '没贴上' if reach is None else f'{reach * 1000:.0f}ms 贴上',
                    st.median(later), later[int(len(later) * .9)],
                    sum(d < 15 for d in later) / len(later),
                    sum(d <= 45 for d in later) / len(later)))
    return out


def lie_video_check(sessions):
    """用测谎录像里**实际看到的绿色准星**核对跟随（11-27）：
    录像没有逐帧时间戳（固定 30 帧/秒），按「准星轨迹 ↔ 鼠标记录里发出的位置」对齐时间（扫偏移取中位误差最小），
    再逐帧算：准星离发出位置（相对鼠标是否 1:1、有没有丢位移）、准星离图形（跟踪器给的目标，即是否跟上）。
    只算小游戏开始 1 秒后（开局滑入不算）。返回 [(名字, 对齐误差, n, 离发出 p50/p90, 离图形 p50/p90/最大, 15px 内占比)]。"""
    import cv2
    import numpy as np
    sys.path.insert(0, str(ROOT))
    from src.capture.cursor import CursorFinder
    finder = CursorFinder()
    lo, hi = min(a for a, _ in sessions) - 60, max(b for _, b in sessions) + 60
    traces = []
    for path in sorted((ROOT / '.runtime/recordings/lie-mouse').glob('*.jsonl')):
        try:
            saved = time.mktime(time.strptime(path.stem[:15], '%Y%m%d-%H%M%S'))
        except ValueError:
            continue
        if lo <= saved <= hi:
            traces.append((saved, path))
    out = []
    for video in sorted((ROOT / '.runtime/recordings/lie-detector').glob('*.avi')):
        try:
            began = time.mktime(time.strptime(video.stem[:15], '%Y%m%d-%H%M%S'))
        except ValueError:
            continue
        if not lo <= began <= hi:
            continue
        cap = cv2.VideoCapture(str(video))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        span = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        match = [p for s, p in traces if began <= s <= began + span + 5]
        if not match:
            cap.release()
            continue
        seen, prev = [], None
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            hit = finder.find(frame, prev, radius=80, kinds=('crosshair',)) if prev else None
            if hit is None:
                hit = finder.find(frame, kinds=('crosshair',))
            seen.append(None if hit is None else (hit.x, hit.y))
            prev = seen[-1]
        cap.release()
        rows = [json.loads(line) for line in match[0].read_text(encoding='utf-8').splitlines()[1:] if line.strip()]
        rows = [r for r in rows if r.get('screen') and r.get('smoothed') and r.get('target')]
        idx = [k for k, p in enumerate(seen) if p is not None]
        if len(rows) < 20 or len(idx) < 20:
            continue
        ox, oy = rows[0]['screen'][0] - rows[0]['smoothed'][0], rows[0]['screen'][1] - rows[0]['smoothed'][1]
        T = np.array([r['t'] for r in rows])
        S = np.array([[r['screen'][0] - ox, r['screen'][1] - oy] for r in rows], float)
        G = np.array([r['target'] for r in rows], float)
        P = np.array([seen[k] for k in idx], float)
        K = np.array(idx, float) / fps

        def at(offset):
            j = np.searchsorted(T, offset + K) - 1
            ok = (j >= 0) & (j < len(T))
            return j, ok
        best = None
        for offset in np.arange(T[0] - K[-1], T[-1], 0.005):
            j, ok = at(offset)
            if ok.sum() < .5 * len(idx):
                continue
            d = P[ok] - S[j[ok]]
            err = float(np.median(np.hypot(*(d - np.median(d, axis=0)).T)))      # 去掉固定偏移再比，偏移各局不同
            if best is None or err < best[0]:
                best = (err, offset)
        if best is None:
            continue
        j, ok = at(best[1])
        ok &= (best[1] + K - T[0]) > 1.0
        if ok.sum() < 10:
            continue
        d = P[ok] - S[j[ok]]
        off = np.median(d, axis=0)                      # 准星相对发出位置的固定偏移（各局不同，11-26：两局约 -30、一局约 0）
        resid = np.hypot(*(d - off).T)                  # 去掉偏移后的残差：相对鼠标有没有丢位移、跟不跟得上发出的点
        raw = np.hypot(*(P[ok] - G[j[ok]]).T)           # 准星直接离图形
        adj = np.hypot(*(P[ok] - off - G[j[ok]]).T)     # 去掉偏移后离图形（准星偏移只是画法时，这才是光标离图形）
        out.append({'name': video.stem[9:15], 'n': int(ok.sum()), 'offset': (round(float(off[0]), 1), round(float(off[1]), 1)),
                    'resid_p50': float(np.median(resid)), 'resid_p90': float(np.percentile(resid, 90)),
                    'raw_p50': float(np.median(raw)), 'raw_p90': float(np.percentile(raw, 90)),
                    'adj_p50': float(np.median(adj)), 'adj_p90': float(np.percentile(adj, 90)), 'adj_max': float(adj.max()),
                    'adj_in15': float(np.mean(adj <= 15)), 'adj_in45': float(np.mean(adj <= 45))})
    return out


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
