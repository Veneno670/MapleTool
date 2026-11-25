"""Offline paired replay of Mode B and the previous One Euro pursuit filter.

No input backends are imported or used. Video tracking is run once, and the same
targets are passed to both mouse filters. Results measure target-following error,
not ground-truth shape accuracy or game success.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.anticheat.human_mouse import HumanPursuitFilter
from src.anticheat.smoothing import OneEuroFilter2D, PursuitFilter

RECORDINGS = ROOT / '.runtime/recordings'
OUT = ROOT / '.runtime/experiments/lie_mouse_b_20261122'
SEEDS = list(range(10))


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def load_traces():
    sequences, excluded, inventory = [], [], []
    for path in sorted((RECORDINGS / 'lie-mouse').glob('*.jsonl')):
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        header = rows[0] if 't' not in rows[0] else {}
        rows = [r for r in rows if 't' in r and 'target' in r]
        t = np.array([r['t'] for r in rows])
        p = np.array([r['target'] for r in rows], float)
        info = dict(file=path.name, rows=len(rows), duration_s=float(t[-1]-t[0]) if len(t) else 0,
                    backend=header.get('backend'), contains_smoothed=any('smoothed' in r for r in rows),
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        inventory.append(info)
        if len(t) < 30 or t[-1]-t[0] < 1:
            excluded.append(info)
            continue
        assert np.all(np.diff(t) > 0), path
        first = rows[0]
        # Logs use integer client->screen translation. Old files lack smoothed.
        offset = np.array(first['screen']) - np.rint(first.get('smoothed', first['target']))
        initial = np.array(first['cursor'], float)-offset if first.get('cursor') else p[0].copy()
        sequences.append(dict(name=path.stem, t=t, target=p, initial=initial, source='trace',
                              info=info))
    return sequences, excluded, inventory


def extract_videos():
    from src.anticheat.tracker.state_machine import LieDetectorStateMachine, DetectorState
    cache = OUT / 'video_targets'
    cache.mkdir(parents=True, exist_ok=True)
    # Explicitly bound preprocessing threads for repeatable offline inference.
    cv2.setNumThreads(2)
    paths = sorted((RECORDINGS / 'lie-detector').glob('*.avi'))
    for vi, path in enumerate(paths, 1):
        dest = cache / (path.stem + '.json')
        if dest.exists():
            print(f'VIDEO {vi}/{len(paths)} cached {path.name}', flush=True)
            continue
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            raise RuntimeError(f'Cannot open {path}')
        fps = cap.get(cv2.CAP_PROP_FPS)
        expected_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        sm = LieDetectorStateMachine(enable_dialog_sentinel=True)
        rows, events, process_ms = [], [], []
        last_state, session, index = sm.state, 0, 0
        started = time.perf_counter()
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            tick = time.perf_counter()
            result = sm.update(frame, timestamp=index/fps)
            process_ms.append((time.perf_counter()-tick)*1000)
            if result.state != last_state:
                events.append(dict(frame=index, t=index/fps, old=last_state.value, new=result.state.value))
                if result.state == DetectorState.ACTIVE:
                    session += 1
                last_state = result.state
            tr = result.track_result
            if result.state == DetectorState.ACTIVE and tr is not None and tr.initialized:
                rows.append(dict(frame=index, t=index/fps, target=[tr.x, tr.y], session=session,
                                 mode=str(getattr(sm.tracker, 'mode', '')), roi=tr.dialog_roi))
            index += 1
        cap.release()
        if index != expected_frames:
            raise RuntimeError(f'Incomplete decode {path.name}: {index}/{expected_frames}')
        save_json(dest, dict(file=path.name, bytes=path.stat().st_size, fps=fps, frames=index,
                            tracked_frames=len(rows), events=events, rows=rows,
                            algorithm=sm.tracker.algorithm_version,
                            device=sm.tracker.detector.device,
                            elapsed_s=time.perf_counter()-started,
                            process_ms_p50=float(np.median(process_ms)),
                            process_ms_p90=float(np.percentile(process_ms, 90))))
        print(f'VIDEO {vi}/{len(paths)} {path.name}: frames={index}, tracked={len(rows)}, '
              f'sessions={session}, wall={time.perf_counter()-started:.1f}s', flush=True)


def load_videos():
    sequences, inventory, excluded = [], [], []
    for path in sorted((OUT/'video_targets').glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        inventory.append({k: v for k, v in data.items() if k != 'rows'})
        if not data['rows']:
            excluded.append(dict(file=data['file'], reason='no_active_targets', rows=0))
        for session in sorted({r['session'] for r in data['rows']}):
            rows = [r for r in data['rows'] if r['session'] == session]
            t = np.array([r['t'] for r in rows])
            if len(rows) < 30 or t[-1]-t[0] < 1:
                excluded.append(dict(file=data['file'], session=session, rows=len(rows)))
                continue
            p = np.array([r['target'] for r in rows], float)
            # No synchronized cursor coordinates exist for every video. Start both
            # at the first target; use real trace starts for the entry experiment.
            sequences.append(dict(name=path.stem+f'-s{session}', t=t, target=p,
                                  initial=np.rint(p[0]), source='video', frames=[r['frame'] for r in rows],
                                  video=data['file'], roi=rows[0]['roi']))
    return sequences, excluded, inventory


def simulate(sequence, mode, seed=0, delay=0):
    target, times = sequence['target'], sequence['t']
    old = PursuitFilter(OneEuroFilter2D(4., .02), deadzone_px=1.5, still_speed=60.,
                        lateral_speed=0., moving_speed=120., entry_s=0.)
    new = HumanPursuitFilter(random.Random(seed))
    points, timings = [], []
    initial = np.rint(sequence['initial'])
    for i, (t, p) in enumerate(zip(times, target)):
        cursor = points[i-1-delay] if i > delay else initial
        started = time.perf_counter_ns()
        if mode == 'old':
            point = old(*p, t)
        elif mode == 'b':
            point = new.step(np.rint(p), t, cursor=cursor)
        else:
            point = p
        timings.append((time.perf_counter_ns()-started)/1000)
        points.append(np.rint(point))
    return np.array(points), np.array(timings)


def vectors(sequence, points, timings):
    t, target = sequence['t'], sequence['target']
    relative = t-t[0]
    error = np.linalg.norm(points-target, axis=1)
    steady = relative >= .3
    delta = np.diff(points, axis=0)
    steps = np.linalg.norm(delta, axis=1)
    valid = (np.diff(t) <= .25) & steady[1:]
    moving_pairs = (steps[:-1] >= 2) & (steps[1:] >= 2) & valid[:-1] & valid[1:]
    reversals = (np.sum(delta[:-1]*delta[1:], axis=1) < 0)[moving_pairs]
    acquired = [i for i in range(len(error)-2) if np.all(error[i:i+3] <= 10)]
    entry = float(relative[acquired[0]]) if acquired else None
    return dict(error=error[steady], early_error=error[~steady], moved=(steps[valid] > 0),
                reversals=reversals, steps=steps[valid], timing=timings,
                entry=entry, all_error=error)


def summary(vs):
    cat = lambda key: np.concatenate([v[key] for v in vs])
    err, early, timing = cat('error'), cat('early_error'), cat('timing')
    rev = cat('reversals')
    entries = [v['entry'] for v in vs if v['entry'] is not None]
    return dict(samples=len(err), error_p50=float(np.percentile(err, 50)),
                error_p90=float(np.percentile(err, 90)), error_p99=float(np.percentile(err, 99)),
                error_max=float(err.max()), over10_pct=float(100*np.mean(err > 10)),
                over20_pct=float(100*np.mean(err > 20)), over30_pct=float(100*np.mean(err > 30)),
                early_p90=float(np.percentile(early, 90)),
                reversal_pct=float(100*np.mean(rev)) if len(rev) else 0., reversal_pairs=len(rev),
                moved_pct=float(100*np.mean(cat('moved'))), step_p99=float(np.percentile(cat('steps'), 99)),
                compute_us_p50=float(np.median(timing)), compute_us_p90=float(np.percentile(timing, 90)),
                entry_s_p50=float(np.median(entries)) if entries else None,
                entry_s_p90=float(np.percentile(entries, 90)) if entries else None,
                entry_never=len(vs)-len(entries))


def evaluate(sequences, group, delay=0):
    collected, per_sequence, seed_summaries = {}, [], []
    for mode in ['raw', 'old', 'b']:
        per_seed = []
        for seed in SEEDS if mode == 'b' else [0]:
            vs = []
            for sequence in sequences:
                points, timings = simulate(sequence, mode, seed, delay)
                v = vectors(sequence, points, timings)
                vs.append(v)
                per_sequence.append(dict(group=group, name=sequence['name'], mode=mode, seed=seed,
                                         delay=delay, **summary([v])))
                if seed == 0 and delay == 0:
                    dest = OUT/'paths'/group
                    dest.mkdir(parents=True, exist_ok=True)
                    np.savez_compressed(dest/(sequence['name']+'-'+mode+'.npz'),
                                        t=sequence['t'], target=sequence['target'], output=points)
            ss = summary(vs)
            per_seed.append(ss)
            seed_summaries.append(dict(mode=mode, seed=seed, **ss))
        collected[mode] = {key: float(np.median([s[key] for s in per_seed]))
                           for key in per_seed[0] if per_seed[0][key] is not None}
        if mode == 'b':
            collected['b_seed_range'] = {key: [min(s[key] for s in per_seed), max(s[key] for s in per_seed)]
                                          for key in ['error_p90', 'early_p90', 'reversal_pct', 'over20_pct']}
    result = dict(group=group, delay=delay, sequences=len(sequences),
                  frames=sum(len(s['t']) for s in sequences),
                  duration_s=sum(float(s['t'][-1]-s['t'][0]) for s in sequences),
                  median_interval_ms=float(np.median(np.concatenate([np.diff(s['t']) for s in sequences]))*1000),
                  summary=collected, per_seed=seed_summaries, per_sequence=per_sequence)
    save_json(OUT/(group+f'-delay{delay}.json'), result)
    print(json.dumps({k: v for k, v in result.items() if k not in ['per_sequence', 'per_seed']}, ensure_ascii=False), flush=True)
    return result


def make_report():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    traces, _, inventory = load_traces()
    videos, video_excluded, vi = load_videos()
    results = {g: json.loads((OUT/(g+'-delay0.json')).read_text(encoding='utf-8'))
               for g in ['traces', 'videos']}
    stress = json.loads((OUT/'traces-delay1.json').read_text(encoding='utf-8'))
    # Benchmark after video inference is finished; omit warm-up run.
    benchmark = {}
    for mode in ['old', 'b']:
        simulate(traces[0], mode)
        times = np.concatenate([simulate(s, mode)[1] for s in traces])
        benchmark[mode] = dict(p50_us=float(np.median(times)), p90_us=float(np.percentile(times, 90)))
    save_json(OUT/'benchmark.json', benchmark)

    feedback, start_distances = [], []
    for s in traces:
        start_distances.append(float(np.linalg.norm(s['initial']-s['target'][0])))
        rows = [json.loads(line) for line in (RECORDINGS/'lie-mouse'/(s['name']+'.jsonl')).read_text().splitlines()]
        rows = [r for r in rows if 't' in r]
        for a, b, c in zip(rows, rows[1:], rows[2:]):
            if c.get('cursor') is not None and np.linalg.norm(np.array(a['screen'])-b['screen']) >= 3:
                feedback.append(np.linalg.norm(np.array(c['cursor'])-b['screen']) <= 1.5)
    save_json(OUT/'feedback.json', dict(samples=len(feedback), latest_command_match_pct=100*float(np.mean(feedback)),
                                      initial_distance_p50=float(np.median(start_distances)),
                                      initial_distance_max=max(start_distances)))

    fig, axes = plt.subplots(2, 2, figsize=(13, 8), layout='constrained')
    colors = ['#16849b', '#df7a28']
    for ax, key, title in [(axes[0, 0], 'error_p90', '稳态目标偏差 P90（像素，越低越贴近）'),
                            (axes[0, 1], 'reversal_pct', '方向反复率（%，越低越少折返）')]:
        for i, mode in enumerate(['old', 'b']):
            vals = [results[g]['summary'][mode][key] for g in ['traces', 'videos']]
            bars = ax.bar(np.arange(2)+(i-.5)*.32, vals, .32, color=colors[i], label=['旧 One Euro','新 B'][i])
            ax.bar_label(bars, fmt='%.2f', padding=3)
        ax.set_xticks([0, 1], ['29 局历史轨迹', '录像重跑目标'])
        ax.set_title(title)
        ax.legend()
        ax.set_ylim(0, ax.get_ylim()[1]*1.18)
        ax.grid(axis='y', alpha=.2)
    rows = results['traces']['per_sequence']
    old = {r['name']: r for r in rows if r['mode']=='old'}
    b = [r for r in rows if r['mode']=='b' and r['seed']==0]
    ax = axes[1, 0]
    xs, ys = [old[r['name']]['error_p90'] for r in b], [r['error_p90'] for r in b]
    ax.scatter(xs, ys, c=colors[1], s=28)
    lim = max(xs+ys)*1.08
    ax.plot([0, lim], [0, lim], '--', color='gray', label='两者相同')
    ax.set(xlabel='旧方案 P90（像素）', ylabel='B P90（像素）', title='每局配对比较：对角线上方表示 B 偏差更大')
    ax.legend()
    worst = max(b, key=lambda r:r['entry_s_p50'])
    sequence = next(s for s in traces if s['name']==worst['name'])
    ax = axes[1, 1]
    for mode, color, label in zip(['old', 'b'], colors, ['旧 One Euro','新 B']):
        points, timing = simulate(sequence, mode)
        error = np.linalg.norm(points-sequence['target'], axis=1)
        ax.plot(sequence['t']-sequence['t'][0], error, color=color, label=label,
                drawstyle='steps-post', marker='.', markersize=3)
    ax.set(xlim=(0, .8), xlabel='开局后秒数', ylabel='目标偏差（像素）', title='最慢进场实例：'+sequence['name'][:15])
    ax.axhline(10, color='gray', linestyle='--', linewidth=.8)
    ax.text(.02, .70, '首两帧间隔 399.5ms；线段表示保持上一输出', transform=ax.transAxes, fontsize=9)
    ax.legend()
    fig.suptitle('测谎鼠标滤波离线对比 · 同输入、各自闭环反馈 · 非通关率', fontsize=16)
    fig.savefig(OUT/'comparison.png', dpi=150)
    plt.close(fig)

    # One short split-screen replay of the newest complete video.
    sequence = videos[-1]
    old_points, _ = simulate(sequence, 'old')
    b_points, _ = simulate(sequence, 'b')
    indices = {frame: i for i, frame in enumerate(sequence['frames'])}
    cap = cv2.VideoCapture(str(RECORDINGS/'lie-detector'/sequence['video']))
    fps = cap.get(cv2.CAP_PROP_FPS)
    out_video = OUT/'latest_comparison.mp4'
    writer = cv2.VideoWriter(str(out_video), cv2.VideoWriter_fourcc(*'mp4v'), fps, (1200, 496))
    if not writer.isOpened():
        raise RuntimeError('Cannot write comparison video')
    roi = sequence['roi']
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        x, y, w, h = [int(v) for v in roi]
        x, y = max(0, x-15), max(0, y-15)
        w, h = min(w+30, frame.shape[1]-x), min(h+30, frame.shape[0]-y)
        canvas = np.full((496, 1200, 3), 24, np.uint8)
        for panel, (points, color, label) in enumerate([(old_points, (185, 160, 20), 'OLD One Euro'),
                                                        (b_points, (40, 125, 235), 'NEW Mode B / seed 0')]):
            crop = frame[y:y+h, x:x+w].copy()
            if index in indices:
                i = indices[index]
                point = tuple(np.rint(points[i]-[x, y]).astype(int))
                target = tuple(np.rint(sequence['target'][i]-[x, y]).astype(int))
                path = np.rint(points[max(0, i-12):i+1]-[x, y]).astype(np.int32)
                cv2.polylines(crop, [path], False, color, 2, cv2.LINE_AA)
                cv2.circle(crop, point, 8, color, 2, cv2.LINE_AA)
                cv2.drawMarker(crop, target, (255, 255, 255), cv2.MARKER_CROSS, 12, 1)
                err = np.linalg.norm(points[i]-sequence['target'][i])
                cv2.putText(canvas, f'target error {err:.1f}px', (panel*600+15, 477), cv2.FONT_HERSHEY_SIMPLEX, .6, color, 1, cv2.LINE_AA)
            canvas[60:440, panel*600:(panel+1)*600] = cv2.resize(crop, (600, 380))
            cv2.putText(canvas, label, (panel*600+15, 25), cv2.FONT_HERSHEY_SIMPLEX, .7, color, 2, cv2.LINE_AA)
        cv2.putText(canvas, 'White +: tracker target | Rings: simulation | Original green cursor remains in recorded image',
                    (15, 49), cv2.FONT_HERSHEY_SIMPLEX, .47, (220, 220, 220), 1, cv2.LINE_AA)
        writer.write(canvas)
        index += 1
    cap.release()
    writer.release()
    check = cv2.VideoCapture(str(out_video))
    assert int(check.get(cv2.CAP_PROP_FRAME_COUNT)) == index
    check.set(cv2.CAP_PROP_POS_FRAMES, sequence['frames'][len(sequence['frames'])//2])
    ok, frame = check.read()
    assert ok
    cv2.imwrite(str(OUT/'video_preview.png'), frame)
    check.release()

    lines = ['# 测谎鼠标滤波 B 与旧方案：离线配对实验', '',
             '实验日期：2026-11-22。结论：B 明显减少方向反复，但常规目标偏差更大、进场更慢；不能视为全面升级。', '',
             '## 样本与方法', '',
             f'- 鼠标日志：30 份，纳入 29 局、{results["traces"]["frames"]:,} 点、{results["traces"]["duration_s"]:.1f} 秒；排除 20261111-052844 的 2 点、0.0016 秒瞬时记录。',
             f'- 录像：完整解码 {len(vi)} 段、{sum(v["frames"] for v in vi):,} 帧；识别产生 {sum(v["tracked_frames"] for v in vi):,} 个 ACTIVE 目标点；有效比较 {len(videos)} 段会话。',
             '- 旧代码：当前 one_euro 分支，4Hz、beta 0.02、静止死区 1.5px、静止速度 60px/s；横向限速与进场延迟均为 0。历史日志本身大多是直跟原始目标，本实验重新运行旧滤波，不把历史实际鼠标当旧滤波输出。',
             '- 新代码：当前已接入 HumanPursuitFilter，包括实际光标反馈、非阻塞进场和 250ms 断流重置。10 个固定种子 0–9，表中 B 数值为各种子总体指标的中位数。',
             '- 配对输入：日志按原始时间间隔；录像由现行 YOLO 状态机按原始 30fps 全帧重算一次，两个滤波共享同一份目标。两组数据有重合，不合并冒充独立样本。',
             '- 本批 30 段录像分辨率均为 1366×768。最新一局 683 个日志点另与正式 MouseFollower 的假后端回放逐帧比对，新旧模式各自均与实验输出完全一致。',
             '- 光标模拟：发送点取整，下帧反馈各自上一次输出；不复用历史旧光标驱动 B。日志开局用真实记录的光标；录像没有统一同步光标，开局均置于首个目标，只用于比较后续跟随。',
             '- 稳态指标：排除每段前 0.3 秒；偏差为模拟输出到识别器目标的欧氏距离，不是到人工标注真目标的距离。P90 表示 90% 样本不超过该值。',
             '- 方向反复：连续两个输出步长均至少 2px、间隔不超过 250ms，方向夹角大于 90° 的比例；分母随方案而变，不能单独代表质量。',
             '- 进场时间：首次连续 3 帧距目标不超过 10px 的时刻；10px 仅为比较阈值，并非游戏命中判定。', '',
             '## 结果', '', '| 数据与指标 | 旧 One Euro | 新 B |', '|---|---:|---:|']
    for group, title in [('traces', '历史轨迹'), ('videos', '录像重跑')]:
        sums = results[group]['summary']
        for key, label, unit in [('error_p50', '稳态偏差 P50', 'px'), ('error_p90', '稳态偏差 P90', 'px'),
                                 ('error_p99', '稳态偏差 P99', 'px'), ('over10_pct', '偏差 >10px', '%'),
                                 ('over20_pct', '偏差 >20px', '%'), ('reversal_pct', '方向反复', '%'),
                                 ('moved_pct', '发生移动的帧比例', '%')]:
            digits = 3 if key == 'over20_pct' else 2
            lines.append(f'| {title} · {label} | {sums["old"][key]:.{digits}f}{unit} | {sums["b"][key]:.{digits}f}{unit} |')
    a = results['traces']['summary']
    lines += ['', '### 进场与随机性', '',
              f'- 历史轨迹开局前 0.3 秒偏差 P90：旧 {a["old"]["early_p90"]:.2f}px，B {a["b"]["early_p90"]:.2f}px。旧方案直接跳至目标；B 从实际光标分帧接近。',
              f'- 进场时间中位数 / P90：旧 0 / 0ms；B {a["b"]["entry_s_p50"]*1000:.1f} / {a["b"]["entry_s_p90"]*1000:.1f}ms。最慢实例（seed 0）为 {worst["name"]}，{worst["entry_s_p50"]*1000:.1f}ms。',
              '- 最慢实例首两次输入相隔 399.5ms，B 第一帧只走一部分，缺少后续输入期间保持该输出；旧方案首帧已到目标。416.1ms 是逐帧进场与真实断流共同造成，不能归为纯计算延迟。该例也造成 B 在排除前 0.3 秒后仍有约 130px 的单点极值。',
              f'- 10 个种子的历史轨迹稳态偏差 P90 范围：{a["b_seed_range"]["error_p90"][0]:.3f}–{a["b_seed_range"]["error_p90"][1]:.3f}px；方向反复率 {a["b_seed_range"]["reversal_pct"][0]:.3f}–{a["b_seed_range"]["reversal_pct"][1]:.3f}%。',
              f'- seed 0 的逐局比较：B 偏差 P90 优于旧方案 {sum(r["error_p90"] < old[r["name"]]["error_p90"] for r in b)}/29 局；B 方向反复率更低 {sum(r["reversal_pct"] < old[r["name"]]["reversal_pct"] for r in b)}/29 局。', '',
              '### 反馈延迟压力测试与计算耗时', '',
              f'- 假设光标读取比理想反馈额外晚 1 帧（历史间隔中位 {results["traces"]["median_interval_ms"]:.1f}ms）：B 偏差 P90 为 {stress["summary"]["b"]["error_p90"]:.2f}px，方向反复 {stress["summary"]["b"]["reversal_pct"]:.2f}%。这是延迟敏感性测试，非本机实测故障。旧滤波不读光标，输出不受此反馈延迟影响。压力测试仍量输出指令，不把它冒充实际延迟光标误差。',
              f'- 历史明显移动步骤 {len(feedback):,} 个中，{100*np.mean(feedback):.3f}% 的下一帧光标与上次指令差不超过 1.5px，现实记录大多符合即时反馈假设。',
              f'- 独立顺序微基准（仅滤波，不含识别与鼠标发送）：旧 P50/P90 {benchmark["old"]["p50_us"]:.1f}/{benchmark["old"]["p90_us"]:.1f}µs，B {benchmark["b"]["p50_us"]:.1f}/{benchmark["b"]["p90_us"]:.1f}µs。两者都远低于一帧约 16.7ms 的预算。', '',
              '## 解释与建议', '',
              'B 的非线性增益、Bézier 过渡和静止死区让鼠标少折返；但它只向当前目标推进一部分，因此在小幅持续移动时保留更大跟随间距。OU 漂移还会加入小幅随机偏移。旧 One Euro 对速度自适应，当前参数在这批数据上更贴近目标。', '',
              'B 的速度上限约束的是内部速度估计，并不是所有输出位移的硬上限；不能只凭该参数宣称鼠标始终限速。非阻塞进场也把原文件同步滑入改成每个检测帧推进一次，低帧率或远距离起点会放大进场延迟。', '',
              '如果优先目标是测谎跟随贴合，建议保留旧方案作为基准；若更看重减少折返，B 有明确收益。下一步值得针对进场和低误差增益调参，再用相同数据复测；本次仅实验，没有修改算法或切换运行配置。', '',
              '## 边界与可复现资料', '',
              '- 录像上的历史绿色光标与图像遮挡保持原样；新旧模拟鼠标不会改变后续视频，因此不能验证鼠标反馈对识别或游戏判定的实际影响。',
              '- 没有逐帧人工标注或判定日志，无法据此宣布通关率、误识别率或真实命中率提升。少折返也可能来自滞后；更贴近识别器输出也可能贴近其噪声，需结合实机结果。',
              '- 录像未产生有效轨迹的片段与短暂会话均单独记录；这些识别结果由共享识别器产生，不是新旧鼠标差异。',
              '- 所有偏差按源图像像素统计，没有跨分辨率归一化；新旧逐点配对使用相同源坐标。',
              '- `trace_inventory.json` / `video_inventory.json`：输入清单、排除项和视频状态转换；`traces-delay0.json` / `videos-delay0.json`：汇总、逐局和逐种子指标。',
              '- `traces-delay1.json`：延迟压力测试；`paths/`：seed 0 输出轨迹；`video_targets/`：逐帧识别缓存；`benchmark.json`：独立计算耗时。',
              '- `comparison.png`：统计图；`latest_comparison.mp4`：最新录像左右对照，白十字为共享目标，彩环为模拟输出，原录像绿色光标仍保留。', '',
              '复现（仓库根目录）：', '', '```powershell',
              '.\\.venv\\Scripts\\python.exe scripts/diagnostics/compare_lie_mouse.py --stage traces',
              '.\\.venv\\Scripts\\python.exe scripts/diagnostics/compare_lie_mouse.py --stage videos',
              '.\\.venv\\Scripts\\python.exe scripts/diagnostics/compare_lie_mouse.py --stage analyze',
              '.\\.venv\\Scripts\\python.exe scripts/diagnostics/compare_lie_mouse.py --stage report', '```', '',
              '视频缓存只适用于本次源码与模型；修改识别代码后应使用新的输出目录重新提取。']
    (OUT/'report.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    manifest = dict(seeds=SEEDS, python=sys.version, numpy=np.__version__, opencv=cv2.__version__,
                    source_hashes={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in [ROOT/'src/anticheat/human_mouse.py', ROOT/'src/anticheat/smoothing.py',
                                             Path(__file__), ROOT/'src/anticheat/models/lie_yolo11s.pt']})
    save_json(OUT/'manifest.json', manifest)
    print('REPORT '+str(OUT/'report.md'), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--stage', choices=['traces', 'videos', 'analyze', 'report'], required=True)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.stage == 'report':
        make_report()
        return
    if args.stage == 'videos':
        extract_videos()
        return
    traces, excluded, inventory = load_traces()
    save_json(OUT/'trace_inventory.json', dict(inventory=inventory, excluded=excluded))
    if args.stage == 'traces':
        evaluate(traces, 'traces')
        evaluate(traces, 'traces', delay=1)
    else:
        videos, excluded, inventory = load_videos()
        save_json(OUT/'video_inventory.json', dict(inventory=inventory, excluded=excluded))
        if videos:
            evaluate(videos, 'videos')


if __name__ == '__main__':
    main()
