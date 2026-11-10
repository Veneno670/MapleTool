"""在评测集上跑当前怪物检测器，输出精确率/召回率/中心误差/耗时，可与基线对比、导出错例图。

    python -m tools.mob_eval.evaluate                                 # 只评已审核的帧
    python -m tools.mob_eval.evaluate --save-baseline                 # 存为基线
    python -m tools.mob_eval.evaluate --set match_threshold=0.8       # 临时改参数 A/B，自动和基线比
    python -m tools.mob_eval.evaluate --dump-errors                   # 误报红框、漏检黄框画到图上

结果写到 .runtime/reports/mob_eval/。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import time

import cv2

from src.common.config import ROOT, load_config
from tools.mob_eval import dataset
from tools.mob_eval.detectors import DetectorCache, detector_cfg, parse_overrides
from tools.mob_eval.metrics import aggregate, match_frame, percentile

REPORTS = ROOT/'.runtime'/'reports'/'mob_eval'
BASELINE = REPORTS/'baseline.json'
COLORS = {'tp': (0, 200, 0), 'fp': (0, 0, 255), 'wrong_species': (255, 0, 255), 'dead_as_alive': (0, 0, 255),
          'fn': (0, 220, 255), 'alive_as_dead': (0, 140, 255), 'ignored': (160, 160, 160)}


def git_rev():
    try:
        return subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def run(root, *, include_unreviewed=False, overrides=None, map_filter=None, dump_dir=None):
    cfg = detector_cfg(load_config(), overrides)
    cache = DetectorCache(cfg)
    frames, timings, skipped = [], [], 0
    for name in dataset.list_names(root):
        doc = dataset.load(name, root)
        if not (doc.get('reviewed') or include_unreviewed) or (map_filter and doc['map_id'] not in map_filter):
            skipped += 1
            continue
        image = cv2.imread(str(dataset.image_path(name, root)), cv2.IMREAD_COLOR)
        detector = cache.get(doc['mob_ids'])
        started = time.perf_counter()
        found = detector.detect(image, started)
        timings.append((time.perf_counter() - started)*1000)
        detections = [{'mob_id': d.mob_id, 'bbox': list(d.bbox), 'action': d.action, 'score': d.score} for d in found]
        events = match_frame(doc.get('labels', []), detections, cfg.get('exclude', []))
        frames.append({'name': name, 'map_id': doc['map_id'], 'tags': doc.get('tags', []), 'events': events})
        if dump_dir is not None and any(e['kind'] not in ('tp', 'dead_ok', 'ignored', 'stray_die') for e in events):
            draw_errors(image, events, Path(dump_dir)/f'{name}.png')
    groups = aggregate(frames)
    errors = [{'name': f['name'], 'kind': e['kind'],
               'gt': e.get('gt') and {k: e['gt'][k] for k in ('mob_id', 'bbox', 'state', 'tags') if k in e['gt']},
               'det': e.get('det') and {k: (round(v, 4) if k == 'score' else v) for k, v in e['det'].items()}}
              for f in frames for e in f['events'] if e['kind'] not in ('tp', 'dead_ok', 'ignored')]
    return {'created_at': datetime.now().isoformat(timespec='seconds'), 'git': git_rev(), 'overrides': overrides or {},
            'frames': len(frames), 'skipped_frames': skipped, 'include_unreviewed': include_unreviewed,
            'detect_ms_p50': percentile(timings, .5), 'detect_ms_p95': percentile(timings, .95),
            'groups': groups, 'errors': errors}


def draw_errors(image, events, path):
    canvas = image.copy()
    for event in events:
        kind = event['kind']
        if kind in ('dead_ok', 'stray_die'):
            continue
        box = (event.get('det') if kind in ('fp', 'wrong_species', 'dead_as_alive', 'tp') else event.get('gt'))['bbox']
        x, y, w, h = (int(round(v)) for v in box)
        color = COLORS.get(kind, (255, 255, 255))
        cv2.rectangle(canvas, (x, y), (x+w, y+h), color, 1 if kind == 'tp' else 2)
        if kind != 'tp':
            text = kind if 'det' not in event else f"{kind} {event['det']['score']:.2f}"
            cv2.putText(canvas, text, (x, max(10, y-4)), cv2.FONT_HERSHEY_SIMPLEX, .4, color, 1, cv2.LINE_AA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), canvas)


def fmt(value, pct=True):
    if value is None:
        return '—'
    return f'{value*100:.1f}%' if pct else f'{value:.1f}'


def table(report, baseline=None):
    rows = ['| 分组 | 精确率 | 召回率 | F1 | TP | 误报 | 漏检 | 中心 dx 中位/p90 | 其他 |',
            '|---|---|---|---|---|---|---|---|---|']
    base_groups = (baseline or {}).get('groups', {})
    for key, g in report['groups'].items():
        b = base_groups.get(key)

        def cell(field):
            text = fmt(g.get(field))
            if b is not None and g.get(field) is not None and b.get(field) is not None:
                delta = (g[field] - b[field])*100
                if abs(delta) >= .05:
                    text += f' ({delta:+.1f})'
            return text
        extra = ', '.join(f'{k}={v}' for k, v in g.items() if k in
                          ('alive_as_dead', 'wrong_species', 'dead_as_alive', 'dead_missed', 'stray_die') and v)
        dx = f"{fmt(g.get('center_dx_median'), False)}/{fmt(g.get('center_dx_p90'), False)}"
        rows.append(f"| {key} | {cell('precision')} | {cell('recall')} | {cell('f1')} | {g['tp']} | {g['fp']} | "
                    f"{g['fn']} | {dx} | {extra} |")
    return '\n'.join(rows)


def markdown(report, baseline=None):
    head = [f"# 怪物识别评测 {report['created_at']}", '',
            f"- 代码 {report['git'] or '?'}，帧数 {report['frames']}（未计入 {report['skipped_frames']}）"
            + ('，含未审核帧' if report['include_unreviewed'] else ''),
            f"- 参数覆盖：{json.dumps(report['overrides'], ensure_ascii=False) if report['overrides'] else '无'}",
            f"- 检测耗时 p50 {fmt(report['detect_ms_p50'], False)} ms，p95 {fmt(report['detect_ms_p95'], False)} ms"]
    if baseline:
        head.append(f"- 对比基线 {baseline.get('created_at')}（代码 {baseline.get('git') or '?'}，"
                    f"帧数 {baseline.get('frames')}）；括号内为百分点变化")
    return '\n'.join(head + ['', table(report, baseline), ''])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=dataset.DEFAULT_ROOT)
    parser.add_argument('--all', action='store_true', help='连未审核的帧一起评（只看趋势，不作结论）')
    parser.add_argument('--set', action='append', default=[], metavar='KEY=VALUE', help='临时覆盖 perception.mobs 参数')
    parser.add_argument('--map', action='append', help='只评这些地图')
    parser.add_argument('--baseline', type=Path, default=BASELINE, help='对比的基线报告')
    parser.add_argument('--save-baseline', action='store_true', help='把本次结果存为基线')
    parser.add_argument('--dump-errors', action='store_true', help='把错例画框存图')
    parser.add_argument('--name', default='', help='报告文件名后缀')
    args = parser.parse_args(argv)

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S') + (f'-{args.name}' if args.name else '')
    dump = REPORTS/f'{stamp}-errors' if args.dump_errors else None
    report = run(args.root, include_unreviewed=args.all, overrides=parse_overrides(args.set),
                 map_filter=set(args.map) if args.map else None, dump_dir=dump)
    if not report['frames']:
        print(f'没有可评的帧（评测集 {dataset.frames_dir(args.root)}；未审核的帧要加 --all）')
        return 1
    baseline = None
    if not args.save_baseline and args.baseline.is_file():
        baseline = json.loads(args.baseline.read_text(encoding='utf-8'))
    REPORTS.mkdir(parents=True, exist_ok=True)
    text = markdown(report, baseline)
    (REPORTS/f'{stamp}.json').write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    (REPORTS/f'{stamp}.md').write_text(text, encoding='utf-8')
    if args.save_baseline:
        BASELINE.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    print(text)
    print(f'报告：{REPORTS/stamp}.md' + (f'；错例图：{dump}' if dump else '') + ('；已存为基线' if args.save_baseline else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
