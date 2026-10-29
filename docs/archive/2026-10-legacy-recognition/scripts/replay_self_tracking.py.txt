"""离线回放人物识别（06A §11）：每段录像独立重算 Pose，逐帧喂给 ``SelfTracker``，输出逐帧 JSONL 与汇总。

    .venv\\Scripts\\python.exe scripts/replay_self_tracking.py <数据集目录> --map 103010000 --mode stationary
        [--labels labels.json] [--overlay 输出目录] [--templates 模板目录] [--out 报告目录]

数据集目录可以是一段录像（含 index.jsonl + PNG），也可以是包含多段录像的上级目录；
每段录像单独统计，互不混合。没有标注时误认/漏识别如实记为 not_measured。
labels.json：{"00012.png": {"feet": [x, y]}, "00013.png": {"absent": true}}，可只标部分帧；
优先用 --labels（仅单段录像时），否则读取录像目录内的 labels.json。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from src.common.config import load_config  # noqa: E402
from src.player.contract import TrackingContext  # noqa: E402
from src.player.tracker import SelfTracker  # noqa: E402

LEGACY = ROOT/'tests/fixtures/player_legacy'


def recordings(dataset: Path):
    return sorted(p.parent for p in Path(dataset).rglob('index.jsonl'))


def read_index(recording: Path):
    rows = []
    for line in (recording/'index.jsonl').read_text(encoding='utf-8').splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def percentiles(values):
    if not values:
        return {'n': 0, 'p50': None, 'p95': None, 'max': None}
    a = np.asarray(values, float)
    return {'n': len(values), 'p50': round(float(np.percentile(a, 50)), 3),
            'p95': round(float(np.percentile(a, 95)), 3), 'max': round(float(a.max()), 3)}


def make_localizer(map_id: str, cfg: dict):
    from src.topology.builder import BuildParams, Physics
    from src.topology.cache import load_or_build
    from src.world.localizer import Localizer
    map_dir = ROOT/'data/maps'/map_id
    graph = load_or_build(map_dir, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    return Localizer(map_dir, graph, cfg)


def context_for(mode: str, pose) -> TrackingContext:
    if mode == 'stationary':
        x = pose.x if pose is not None and pose.ok and pose.x is not None else 0.
        return TrackingContext('stationary', 1, (pose.platform_id if pose is not None else None, float(x), 8.))
    return TrackingContext(mode, 1)


def draw(image, obs):
    out = image.copy()
    if obs.position == 'visual':
        color = (180, 220, 60) if obs.evidence == 'strong' else (0, 150, 255)
        x, y = (int(round(v)) for v in obs.feet_screen)
        cv2.drawMarker(out, (x, y), color, cv2.MARKER_CROSS, 14, 2)
        if obs.nametag_box:
            bx, by, bw, bh = (int(round(v)) for v in obs.nametag_box)
            cv2.rectangle(out, (bx, by), (bx+bw, by+bh), color, 1)
    elif obs.position == 'estimated':
        x, y = obs.feet_screen
        ex, ey = obs.error_screen
        cv2.drawMarker(out, (int(x), int(y)), (0, 0, 255), cv2.MARKER_TILTED_CROSS, 14, 1)
        cv2.rectangle(out, (int(x-ex), int(y-ey)), (int(x+ex), int(y+ey)), (0, 0, 255), 1)
    for r in obs.others:
        cv2.circle(out, (int(r.x), int(r.y)), int(r.r), (255, 0, 0) if r.trusted else (128, 128, 128), 1)
    cv2.putText(out, f'{obs.identity}/{obs.position}/{obs.reason}', (240, 36),
                cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 255, 255), 1)
    return out


def replay(recording: Path, *, map_id: str, mode: str, cfg: dict, templates: Path,
           labels: dict | None, overlay: Path | None, frames_out):
    localizer = make_localizer(map_id, cfg)
    perception = cfg['perception']
    tracker = SelfTracker(templates, perception['self_tracking'], float(perception.get('screen_to_world', 1.)),
                          perception.get('exclude', []))
    tol = tracker.p.label_tolerance_px
    counts = {k: Counter() for k in ('identity', 'position', 'evidence', 'reason')}
    switches = rejected = 0
    scene_ok = scene_total = 0
    inliers, residuals, elapsed = [], [], []
    wrong = missed = labelled = 0
    est_total = est_inside = 0
    active: set[str] = set()
    for row in read_index(recording):
        path = recording/row['file']
        image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            continue
        ts = float(row['timestamp'])
        keys = set(row.get('keys') or ())
        for key in ('left', 'right'):
            if (key in keys) != (key in active):
                localizer.on_key(key, key in keys, ts, keys)
        active = keys
        pose = localizer.update(image, ts)
        started = time.perf_counter()
        obs = tracker.update(image, pose, context_for(mode, pose), ts, int(row.get('frame_id', 0)))
        ms = (time.perf_counter()-started)*1000
        elapsed.append(ms)
        for name in ('identity', 'position', 'evidence'):
            counts[name][getattr(obs, name)] += 1
        counts['reason'][obs.reason] += 1
        switches += obs.reason == 'identity_switched'
        rejected += obs.reason.startswith('challenger_rejected')
        scene = obs.diag.get('scene')
        if scene is not None:
            scene_total += 1
            scene_ok += bool(scene['ok'])
            if scene['ok']:
                inliers.append(scene['inlier_ratio'])
                residuals.append(scene['residual'])
        label = (labels or {}).get(row['file'])
        if label is not None:
            labelled += 1
            truth = label.get('feet')
            if truth is not None:
                if obs.position == 'unusable':
                    missed += 1
                elif math.dist(obs.feet_screen, truth) > tol:
                    wrong += 1
                if obs.position == 'estimated':
                    est_total += 1
                    ex, ey = obs.error_screen
                    est_inside += abs(obs.feet_screen[0]-truth[0]) <= ex and abs(obs.feet_screen[1]-truth[1]) <= ey
            elif label.get('absent') and obs.position != 'unusable':
                wrong += 1
        record = dict(obs.brief(), file=row['file'], recording=str(recording), ms=round(ms, 2),
                      pose_ok=pose.ok, others=len(pose.others))
        frames_out.write(json.dumps(record, ensure_ascii=False)+'\n')
        if overlay is not None:
            target = overlay/recording.name
            target.mkdir(parents=True, exist_ok=True)
            ok, data = cv2.imencode('.png', draw(image, obs))
            if ok:
                (target/row['file']).write_bytes(data.tobytes())
    n = sum(counts['identity'].values())
    share = lambda c: {k: round(v/n, 3) for k, v in sorted(c.items())} if n else {}
    return {
        'recording': str(recording), 'frames': n, 'mode': mode,
        'identity': share(counts['identity']), 'position': share(counts['position']),
        'evidence': share(counts['evidence']), 'reasons': dict(counts['reason'].most_common()),
        'identity_switches': switches, 'challenger_rejected': rejected,
        'scene_success_rate': round(scene_ok/scene_total, 3) if scene_total else None,
        'scene_inlier_ratio': percentiles(inliers), 'scene_residual_px': percentiles(residuals),
        'ms': percentiles(elapsed),
        'labels': ({'labelled': labelled, 'wrong_frames': wrong, 'missed_frames': missed,
                    'estimated_frames': est_total,
                    'estimated_truth_inside_error': round(est_inside/est_total, 3) if est_total else None}
                   if labels else 'not_measured'),
    }


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dataset', type=Path)
    ap.add_argument('--map', required=True, help='地图 ID，例如 103010000')
    ap.add_argument('--mode', choices=('stationary', 'patrol'), default='stationary')
    ap.add_argument('--labels', type=Path)
    ap.add_argument('--overlay', type=Path)
    ap.add_argument('--templates', type=Path, default=LEGACY, help='角色模板目录（默认旧录像对应的 legacy 模板）')
    ap.add_argument('--out', type=Path, default=ROOT/'.runtime/replay_self_tracking')
    args = ap.parse_args(argv)
    found = recordings(args.dataset)
    if not found:
        print(f'没有找到 index.jsonl：{args.dataset}')
        return 2
    cfg = load_config()
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    reports = []
    with open(args.out/f'{stamp}-frames.jsonl', 'w', encoding='utf-8') as frames:
        for recording in found:
            labels = None
            if args.labels is not None and len(found) == 1:
                labels = json.loads(args.labels.read_text(encoding='utf-8'))
            elif (recording/'labels.json').is_file():
                labels = json.loads((recording/'labels.json').read_text(encoding='utf-8'))
            report = replay(recording, map_id=args.map, mode=args.mode, cfg=cfg, templates=args.templates,
                            labels=labels, overlay=args.overlay, frames_out=frames)
            reports.append(report)
            print(json.dumps(report, ensure_ascii=False))
    summary = {'dataset': str(args.dataset), 'map': args.map, 'mode': args.mode,
               'templates': str(args.templates), 'recordings': reports}
    (args.out/f'{stamp}-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'报告：{args.out/(stamp+"-summary.json")}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
