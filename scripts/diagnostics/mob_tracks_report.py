"""怪物轨迹离线分析：python scripts/diagnostics/mob_tracks_report.py RUN_DIRECTORY [...] [--map-id ID]

读运行记录里的 ``mob_tracks``（每个怪物识别帧一条，见 ``src/perception/engine.py`` 的 ``MOB_TRACK_COLUMNS``），
为追怪设计（docs/backlog/MOB_CHASE.md 阶段 0）统计：
- 怪脚底与平台表面的高差（平台映射容差该取多少）、各平台出现次数；
- 同一只怪的平台变化：持续换到别的平台（真的过去了）还是交界处来回跳；离开平台表面的腾空段（跳跃）；
- 刷新点 ``rx0/rx1`` 是否限制了怪的活动范围；
- 实测走速、走 / 停时长、掉头间隔；
- 位置预测误差：按「不动」「跟踪器速度」「速度限幅」预测 h 秒后的位置，与真实识别比；
- 追怪机会：人物框内没怪、但本平台有打不到的活怪的时长，以及这些怪多久后自己进框。
只用真实识别帧（``seen_age_s == 0``）和活怪动作（不含 die*、die_hp）。结果打印并写到 ``.runtime/analysis/mob_tracks/``。
"""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime
import glob
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[2]
COLUMNS = ('track_id', 'mob_id', 'world_x', 'world_feet_y', 'world_bbox', 'velocity', 'action', 'seen_age_s',
           'fresh', 'in_range', 'attack_ready', 'killed_by_hp', 'score', 'bbox', 'first_seen_age_s')
HORIZONS = (0.25, 0.5, 1.0, 1.5, 2.0)


def pct(values, *ps):
    s = sorted(values)
    return [round(s[min(len(s)-1, int(len(s)*p))], 1) for p in ps] if s else [None]*len(ps)


def load_frames(directories, window=None):
    """window=(t0, t1)：只取这段截图时刻内的帧（同一进程的 perf_counter，与战斗事件时间戳同一时钟）。"""
    frames, maps = [], Counter()
    for directory in directories:
        for path in sorted(glob.glob(str(Path(directory) / 'records-*.jsonl'))):
            with open(path, encoding='utf-8') as stream:
                for line in stream:
                    if '"mob_tracks"' in line[:60]:
                        data = json.loads(line)['data']
                        if window is None or window[0] <= data['timestamp'] <= window[1]:
                            frames.append(data)
                    elif '"health"' in line[:60]:
                        maps[json.loads(line)['data'].get('map_id')] += 1
    frames.sort(key=lambda f: f['timestamp'])
    return frames, maps


def session_window(path):
    """战斗事件文件的首末时间戳。"""
    first = last = None
    with open(path, encoding='utf-8') as stream:
        for line in stream:
            t = json.loads(line).get('timestamp')
            if t is not None:
                first = t if first is None else first
                last = t
    return first, last


def track_fates(frames):
    """每条轨迹的起止、是否死亡（死亡动作或空血条判死）、最后一次真实识别的位置与屏幕 x。"""
    fates = {}
    for f in frames:
        me = f.get('self') or {}
        fw, fs = me.get('feet_world'), me.get('feet_screen')
        for row in f['mobs']:
            m = dict(zip(COLUMNS, row))
            fate = fates.setdefault(m['track_id'], {'mob_id': m['mob_id'], 'first': f['timestamp'],
                                                    'died': False, 'last': None, 'x': None, 'y': None,
                                                    'screen_x': None, 'vx': 0., 'first_x': None, 'first_y': None})
            if str(m['action']).startswith('die') or m['killed_by_hp']:
                fate['died'] = True
            if m['seen_age_s'] == 0 and m['world_x'] is not None and not str(m['action']).startswith('die'):
                if fate['first_x'] is None:
                    fate.update(first_x=m['world_x'], first_y=m['world_feet_y'])
                fate.update(last=f['timestamp'], x=m['world_x'], y=m['world_feet_y'],
                            vx=(m['velocity'] or (0, 0))[0],
                            screen_x=None if not (fw and fs) else m['world_x'] - fw[0] + fs[0])
    return fates


def stitch(fates, gap_s=.7, distance_px=60.):
    """没死就断掉的轨迹，若同种怪很快在附近出现新编号，视为同一只：返回 {track_id: 根编号}。"""
    roots = {}
    ended = sorted((tid for tid, f in fates.items() if f['last'] is not None), key=lambda t: fates[t]['first'])
    open_ends = []        # (结束时刻, 根编号, 末位置, 速度)
    for tid in ended:
        f = fates[tid]
        best = None
        for item in open_ends:
            end_t, root, x, y, vx, mob_id = item
            dt = f['first'] - end_t
            if mob_id != f['mob_id'] or not 0 < dt <= gap_s or y is None:
                continue
            if best is None or dt < best[0]:
                best = (dt, item)
        root = tid
        if best is not None and f['first_x'] is not None                 and abs(f['first_x'] - (best[1][2] + max(-60., min(60., best[1][4]*best[0])))) <= distance_px \
                and abs(f['first_y'] - best[1][3]) <= 40:
            root = best[1][1]
            open_ends.remove(best[1])
        roots[tid] = root
        if not f['died']:
            open_ends.append((f['last'], root, f['x'], f['y'], f['vx'], f['mob_id']))
        open_ends = [e for e in open_ends if f['first'] - e[0] <= gap_s]
    return roots


class Surfaces:
    """拓扑平台的地面线段：给定世界 x，返回各平台在该处的表面 y。"""
    def __init__(self, map_id):
        graph = json.loads((ROOT/'data'/'maps'/map_id/'topology.json').read_text(encoding='utf-8'))['graph']
        self.segments = [(p['id'], s['x1'], s['y1'], s['x2'], s['y2']) for p in graph['platforms'] for s in p['segments']]
        self.bounds = {p['id']: (p['segments'][0]['x1'], p['segments'][-1]['x2']) for p in graph['platforms']}

    def nearest(self, x, y):
        """(平台, 脚底 − 表面)：取 |高差| 最小的平台；负数表示脚底在表面上方。"""
        best = None
        for pid, x1, y1, x2, y2 in self.segments:
            if x1 <= x <= x2:
                sy = y1 if x2 == x1 else y1 + (x-x1)*(y2-y1)/(x2-x1)
                if best is None or abs(y-sy) < abs(best[1]):
                    best = (pid, y-sy)
        return best


def tracks_from(frames, roots=None):
    tracks = defaultdict(list)
    for f in frames:
        for row in f['mobs']:
            m = dict(zip(COLUMNS, row))
            if (m['seen_age_s'] == 0 and m['world_x'] is not None and not str(m['action']).startswith('die')):
                tracks[(roots or {}).get(m['track_id'], m['track_id'])].append((f['timestamp'], m['world_x'], m['world_feet_y'], m['action'],
                                              m['in_range'], (m['velocity'] or (0, 0))[0], m['mob_id']))
    return tracks


def platform_analysis(tracks, surfaces, tolerance):
    residuals, counts, mapped = [], Counter(), {}
    for tid, pts in tracks.items():
        seq = []
        for t, x, y, *_ in pts:
            hit = surfaces.nearest(x, y)
            if hit:
                residuals.append(hit[1])
            seq.append(hit[0] if hit and abs(hit[1]) <= tolerance else None)
            if seq[-1] is not None:
                counts[seq[-1]] += 1
        mapped[tid] = seq
    # 平台变化：新平台连续出现 >= 3 帧且之后 0.5s 内没回原平台才算「真的过去」，否则算跳动
    crossings, flickers = [], 0
    for tid, seq in mapped.items():
        pts = tracks[tid]
        stable, i = None, 0
        while i < len(seq):
            p = seq[i]
            if p is None or p == stable:
                i += 1
                continue
            j = i
            while j < len(seq) and seq[j] == p:
                j += 1
            run_s = pts[j-1][0]-pts[i][0]
            if stable is None:
                stable = p
            elif j-i >= 3 and run_s >= .3:
                crossings.append({'track_id': tid, 'mob_id': pts[i][6], 'from': stable, 'to': p,
                                  't': round(pts[i][0], 2), 'x': pts[i][1], 'feet_y': pts[i][2],
                                  'before_x': pts[i-1][1], 'before_y': pts[i-1][2]})
                stable = p
            else:
                flickers += 1
            i = j
    # 腾空：脚底高于最近平台表面 > 20px，连续 >= 2 帧
    airborne = []
    for tid, pts in tracks.items():
        run = []
        for t, x, y, *_ in pts:
            hit = surfaces.nearest(x, y)
            if hit and hit[1] < -20:
                run.append((t, x, y, hit[0], hit[1]))
            else:
                if len(run) >= 2:
                    airborne.append({'track_id': tid, 't': round(run[0][0], 2), 'seconds': round(run[-1][0]-run[0][0], 2),
                                     'x': [run[0][1], run[-1][1]], 'max_rise': round(-min(r[4] for r in run), 1),
                                     'platform_below': run[0][3]})
                run = []
    return residuals, counts, crossings, flickers, airborne


def motion_analysis(tracks):
    speeds, move_runs, stop_runs, turn_gaps = [], [], [], []
    for pts in tracks.values():
        # 0.3s 以上基线的位移速度，压住小地图量化与框抖动
        samples = []
        j = 0
        for i, (t, x, *_rest) in enumerate(pts):
            while j < i and t-pts[j][0] > .45:
                j += 1
            if t-pts[j][0] >= .3:
                samples.append((t, (x-pts[j][1])/(t-pts[j][0])))
        for t, v in samples:
            if abs(v) > 25:
                speeds.append(abs(v))
        state, since, last_dir, last_turn = None, None, None, None
        for t, v in samples:
            s = 'move' if abs(v) > 25 else 'stop'
            if s != state:
                if state is not None:
                    (move_runs if state == 'move' else stop_runs).append(t-since)
                state, since = s, t
            if s == 'move':
                d = 1 if v > 0 else -1
                if last_dir is not None and d != last_dir:
                    if last_turn is not None:
                        turn_gaps.append(t-last_turn)
                    last_turn = t
                last_dir = d
    return speeds, move_runs, stop_runs, turn_gaps


def prediction_analysis(tracks, clamp_px):
    errors = {h: defaultdict(list) for h in HORIZONS}
    for pts in tracks.values():
        times = [p[0] for p in pts]
        for t, x, _y, _a, _ir, vx, _m in pts:
            for h in HORIZONS:
                k = bisect_left(times, t+h)
                best = min((c for c in (k-1, k) if 0 <= c < len(pts)), key=lambda c: abs(times[c]-t-h), default=None)
                if best is None or abs(times[best]-t-h) > .06:
                    continue
                actual = pts[best][1]
                e = errors[h]
                e['不动'].append(abs(actual-x))
                e['跟踪器速度'].append(abs(actual-(x+vx*h)))
                e[f'速度限幅±{clamp_px}'].append(abs(actual-(x+max(-clamp_px, min(clamp_px, vx*h)))))
    return errors


def opportunity_analysis(frames, tracks, surfaces, tolerance, roots=None, endings=None):
    """人物在平台上、技能框内没有活怪，但同平台有打不到的活怪：记时长、最近距离、它多久后自己进框。
    没进框的按这只怪最后的结局分：死了（被别人打死或在框外判死）/ 走出视野 / 跟丢。"""
    roots, endings = roots or {}, endings or {}
    fates_missed = Counter()
    enter = {}
    for tid, pts in tracks.items():
        enter[tid] = [p[0] for p in pts if p[4]]
    total = idle = chance = 0.
    distances, waits = [], []
    prev = None
    for f in frames:
        t = f['timestamp']
        dt = 0. if prev is None else min(.3, t-prev)
        prev = t
        pose = f['pose']
        if not pose.get('ok') or pose.get('platform') is None or pose.get('x') is None:
            continue
        total += dt
        live = [dict(zip(COLUMNS, r)) for r in f['mobs']]
        live = [m for m in live if m['fresh'] and m['world_x'] is not None and not str(m['action']).startswith('die')]
        if any(m['in_range'] for m in live):
            continue
        idle += dt
        same = []
        for m in live:
            hit = surfaces.nearest(m['world_x'], m['world_feet_y'])
            if hit and abs(hit[1]) <= tolerance and hit[0] == pose['platform']:
                same.append(m)
        if not same:
            continue
        chance += dt
        near = min(same, key=lambda m: abs(m['world_x']-pose['x']))
        distances.append(abs(near['world_x']-pose['x']))
        root = roots.get(near['track_id'], near['track_id'])
        later = [e for e in enter.get(root, ()) if e > t]
        waits.append(later[0]-t if later else None)
        if not later:
            fates_missed[endings.get(root, 'unknown')] += dt
    return total, idle, chance, distances, waits, fates_missed


def rx_analysis(tracks, surfaces, map_id, tolerance):
    doc = json.loads((ROOT/'data'/'maps'/map_id/'map.json').read_text(encoding='utf-8'))
    seg_platform = {}
    graph = json.loads((ROOT/'data'/'maps'/map_id/'topology.json').read_text(encoding='utf-8'))['graph']
    for p in graph['platforms']:
        for s in p['segments']:
            seg_platform[s['id']] = p['id']
    zones = defaultdict(set)
    for life in doc.get('life', ()):
        if life.get('type') == 'm' and seg_platform.get(life.get('fh')) is not None:
            zones[seg_platform[life['fh']]].add((life.get('rx0'), life.get('rx1')))
    inside = outside = 0
    examples = []
    for pts in tracks.values():
        for t, x, y, *_ in pts:
            hit = surfaces.nearest(x, y)
            if not hit or abs(hit[1]) > tolerance or hit[0] not in zones:
                continue
            ranges = zones[hit[0]]
            if any(lo is not None and lo-5 <= x <= hi+5 for lo, hi in ranges):
                inside += 1
            else:
                outside += 1
                if len(examples) < 10:
                    examples.append({'platform': hit[0], 'x': x, 'zones': sorted(ranges)})
    return {str(k): sorted(v) for k, v in zones.items()}, inside, outside, examples


def endings_of(fates, roots, view_w=1366, edge_px=60):
    """每只怪（接上断开后的根编号）的结局：died / left_view（最后在屏幕左右边缘 edge_px 内）/ lost。"""
    last = {}
    for tid, f in fates.items():
        root = roots.get(tid, tid)
        if f['last'] is not None and (root not in last or f['last'] >= last[root]['last']):
            last[root] = f
        elif f['died'] and root in last and f['first'] >= last[root]['first']:
            last[root] = dict(last[root], died=True)
    result = {}
    for root, f in last.items():
        sx = f['screen_x']
        result[root] = ('died' if f['died'] else 'left_view' if sx is not None and (sx < edge_px or sx > view_w-edge_px)
                        else 'lost')
    return result


def report(directories, map_id=None, tolerance=12., clamp_px=60, window=None):
    frames, maps = load_frames(directories, window)
    if not frames:
        raise SystemExit('没有 mob_tracks 记录（diagnostics.mob_tracks 未开启，或运行早于该功能）')
    map_id = map_id or maps.most_common(1)[0][0]
    surfaces = Surfaces(map_id)
    fates = track_fates(frames)
    roots = stitch(fates)
    endings = endings_of(fates, roots)
    tracks = tracks_from(frames, roots)
    out = {'runs': [str(d) for d in directories], 'map_id': map_id, 'frames': len(frames),
           'minutes': round((frames[-1]['timestamp']-frames[0]['timestamp'])/60, 1),
           'modes': Counter((f.get('context') or {}).get('mode') for f in frames).most_common(),
           'player_platforms': Counter(f['pose'].get('platform') for f in frames).most_common(5),
           'mob_ids': Counter(p[6] for pts in tracks.values() for p in pts).most_common(),
           'tracks_raw': len(fates), 'tracks': len(tracks), 'points': sum(map(len, tracks.values())),
           'stitched': sum(1 for t, r in roots.items() if t != r),
           'endings': Counter(endings.values()).most_common()}
    life = [pts[-1][0]-pts[0][0] for pts in tracks.values()]
    out['lifetime_s_p50_p90_max'] = pct(life, .5, .9) + [round(max(life), 1) if life else None]
    residuals, counts, crossings, flickers, airborne = platform_analysis(tracks, surfaces, tolerance)
    near = [r for r in residuals if abs(r) <= 60]
    out['feet_minus_surface'] = {'p5_p25_p50_p75_p95': pct(near, .05, .25, .5, .75, .95),
                                 f'within_{tolerance:g}px': round(sum(abs(r) <= tolerance for r in residuals)/len(residuals), 3)}
    out['mob_platforms'] = counts.most_common(10)
    out['platform_crossings'] = {'count': len(crossings), 'flickers': flickers,
                                 'pairs': Counter(f"P{c['from']}→P{c['to']}" for c in crossings).most_common(),
                                 'examples': crossings[:15]}
    out['airborne'] = {'count': len(airborne), 'examples': airborne[:15]}
    zones, inside, outside, examples = rx_analysis(tracks, surfaces, map_id, tolerance)
    out['rx_zones'] = {'zones_by_platform': zones, 'points_inside': inside, 'points_outside': outside,
                       'outside_examples': examples}
    speeds, move_runs, stop_runs, turn_gaps = motion_analysis(tracks)
    out['motion'] = {'speed_px_s_p25_p50_p75_p90': pct(speeds, .25, .5, .75, .9), 'speed_samples': len(speeds),
                     'move_run_s_p50_p90': pct(move_runs, .5, .9), 'stop_run_s_p50_p90': pct(stop_runs, .5, .9),
                     'turn_interval_s_p25_p50_p75': pct(turn_gaps, .25, .5, .75), 'turns': len(turn_gaps)}
    errors = prediction_analysis(tracks, clamp_px)
    out['prediction_error_px'] = {f'{h}s': {k: {'p50': pct(v, .5)[0], 'p90': pct(v, .9)[0], 'n': len(v)}
                                            for k, v in e.items()} for h, e in errors.items()}
    total, idle, chance, distances, waits, missed = opportunity_analysis(frames, tracks, surfaces, tolerance, roots, endings)
    came = [w for w in waits if w is not None]
    out['chase_opportunity'] = {
        'located_minutes': round(total/60, 1), 'idle_share': round(idle/total, 3) if total else None,
        'same_platform_out_of_range_share': round(chance/total, 3) if total else None,
        'nearest_distance_px_p25_p50_p75_p90': pct(distances, .25, .5, .75, .9),
        'entered_range_later_share': round(len(came)/len(waits), 3) if waits else None,
        'wait_until_in_range_s_p25_p50_p75_p90': pct(came, .25, .5, .75, .9),
        'entered_within_1s_share': round(sum(w <= 1 for w in came)/len(waits), 3) if waits else None,
        'not_entered_by_ending_share': {k: round(v/chance, 3) for k, v in missed.most_common()} if chance else {}}
    return out


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('runs', nargs='+', type=Path)
    parser.add_argument('--map-id')
    parser.add_argument('--tolerance', type=float, default=12.)
    parser.add_argument('--session', type=Path, help='只分析这个战斗事件文件（.runtime/combat/*-events.jsonl）的时间段')
    parser.add_argument('--output', type=Path, default=ROOT/'.runtime'/'analysis'/'mob_tracks')
    args = parser.parse_args(argv)
    window = session_window(args.session) if args.session else None
    out = report(args.runs, args.map_id, args.tolerance, window=window)
    if args.session:
        out['session'] = str(args.session)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output/f"{datetime.now():%Y%m%d-%H%M%S}-{out['map_id']}.json"
    path.write_text(text + '\n', encoding='utf-8')
    print(text)
    print(f'已写入 {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
