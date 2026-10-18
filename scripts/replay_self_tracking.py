"""离线回放人物识别：逐帧喂给 ``SelfTracker``，输出汇总 JSON（06A §11）。

用法：
    python scripts/replay_self_tracking.py --dataset .runtime/datasets/m4 --out report.json
    python scripts/replay_self_tracking.py --dataset .runtime/datasets/m4/standing --mode stationary

数据集是既有录制格式：每个录制目录里有 ``index.jsonl`` 与逐帧 PNG；index 每行带
``file`` / ``timestamp`` / ``poset``。没有标注时，误认帧与漏识别帧如实记为 ``not_measured``。
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.contract import OtherDot
from src.player.contract import TrackingContext
from src.player.tracker import SelfTracker
from src.world.localizer import Pose


def _percentiles(values):
    if not values:
        return {'p50': None, 'p95': None, 'n': 0}
    array = np.asarray(values, dtype=float)
    return {'p50': round(float(np.percentile(array, 50)), 3),
            'p95': round(float(np.percentile(array, 95)), 3), 'n': len(values)}


def recordings(dataset: Path):
    return sorted(path.parent for path in dataset.rglob('index.jsonl'))


def read_index(recording: Path):
    rows = []
    for line in (recording / 'index.jsonl').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def pose_from(row: dict, fallback_step=None) -> Pose:
    pose = row.get('pose') or {}
    minimap = pose.get('minimap') or {}
    box = minimap.get('inner_box')
    result = None
    if box is not None:
        result = MinimapResult(True, '', tuple(box), tuple(minimap.get('offset') or (0, 0)),
                               float(minimap.get('score', 1.)),
                               bool(minimap.get('held', False)),
                               minimap.get('dot'), None, int(minimap.get('area', 0)),
                               float(row.get('timestamp', 0.)), [], 1.,
                               float(minimap.get('confidence', 1.)), False)
    raw = pose.get('raw')
    step = pose.get('step') or fallback_step
    dots = []
    for dot in pose.get('others') or ():
        try:
            dots.append(OtherDot(dot['kind'], tuple(dot['canvas']), tuple(dot['world_feet']),
                                 float(dot.get('confidence', 1.)),
                                 bool(dot.get('confirmed', False)),
                                 bool(dot.get('ambiguous', False))))
        except (KeyError, TypeError, ValueError):
            continue
    return Pose(bool(pose.get('ok')), str(pose.get('reason', '')), float(row.get('timestamp', 0.)),
                None if raw is None else float(raw[0]), None if raw is None else float(raw[1]),
                None if pose.get('x') is None else float(pose['x']),
                None if pose.get('feet_y') is None else float(pose['feet_y']),
                pose.get('platform'), pose.get('rope'), result, tuple(dots),
                None if step is None else (float(step[0]), float(step[1])))


def labels_for(path: Path | None):
    """标注格式：{"frames": [{"file": "...", "player_feet": [x, y]}]}。"""
    if path is None or not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding='utf-8'))
    result = {}
    for row in document.get('frames', ()):
        feet = row.get('player_feet')
        if feet is not None:
            result[str(row.get('file'))] = (float(feet[0]), float(feet[1]))
    return result


def replay(dataset: Path, *, mode='patrol', template_dir=None, labels=None, max_frames=None,
           frame_size=None):
    cfg = load_config()
    character = cfg.get('character', {})
    directory = (Path(template_dir) if template_dir
                 else ROOT / character.get('template_dir', 'data/templates/player'))
    params_cfg = cfg['perception']['self_tracking']
    tracker = SelfTracker(directory, params_cfg, float(cfg['perception'].get('screen_to_world', 1.)),
                          cfg['perception'].get('exclude', []))
    step = None
    per_scene = {}
    label_feet = labels_for(labels)
    tolerance = float(params_cfg['label_tolerance_px'])
    total = 0
    started = time.perf_counter()
    for recording in recordings(dataset):
        rows = read_index(recording)
        if max_frames:
            rows = rows[:max_frames]
        session = 0
        for row in rows:
            image_path = recording / row['file']
            if not image_path.is_file():
                continue
            image = cv2.imread(str(image_path))
            if image is None:
                continue
            if frame_size is not None and image.shape[:2] != frame_size:
                continue
            ts = float(row.get('timestamp', 0.))
            pose = pose_from(row, step)
            if mode == 'stationary':
                platform = pose.platform_id if pose.platform_id is not None else 0
                context = TrackingContext('stationary', session, (platform, pose.x or 0.,
                                                                  cfg['motion']['min_tolerance']))
            else:
                context = TrackingContext(mode, session)
            began = time.perf_counter()
            observation = tracker.update(image, pose, context, ts, int(row.get('frame_id', total)))
            elapsed_ms = (time.perf_counter() - began) * 1000.
            scene = row.get('scene') or recording.parent.name
            bucket = per_scene.setdefault(scene, {'frames': 0, 'identity': Counter(),
                                                  'position': Counter(), 'evidence': Counter(),
                                                  'ms': [], 'errors': [], 'estimated': 0,
                                                  'scene_ok': 0, 'estimate_ok': 0,
                                                  'candidates': 0, 'misidentified': 0,
                                                  'labelled': 0, 'missed': 0})
            bucket['frames'] += 1
            bucket['identity'][observation.identity] += 1
            bucket['position'][observation.position] += 1
            bucket['evidence'][observation.evidence] += 1
            bucket['ms'].append(elapsed_ms)
            bucket['scene_ok'] += bool(observation.diag.get('scene_ok'))
            bucket['estimate_ok'] += bool(observation.diag.get('estimate_ok'))
            bucket['candidates'] += int(observation.diag.get('candidates', 0))
            if observation.error_screen is not None:
                bucket['estimated'] += 1
                bucket['errors'].append(max(observation.error_screen))
            key = f"{scene}/{row['file']}" if labels else None
            if labels:
                truth = label_feet.get(row['file']) or label_feet.get(key)
                if truth is not None:
                    bucket['labelled'] += 1
                    if observation.feet_screen is None:
                        bucket['missed'] += 1
                    elif math.dist(observation.feet_screen, truth) > tolerance:
                        bucket['misidentified'] += 1
            total += 1
    report = {'dataset': str(dataset), 'mode': mode, 'frames': total,
              'template_dir': str(directory), 'templates_ready': tracker.ready,
              'template_missing': list(tracker.missing),
              'label_tolerance_px': tolerance,
              'labels': 'measured' if labels else 'not_measured',
              'wall_s': round(time.perf_counter() - started, 3)}
    scenes = {}
    for name, bucket in sorted(per_scene.items()):
        frames = max(1, bucket['frames'])
        scenes[name] = {
            'frames': bucket['frames'],
            'identity': dict(bucket['identity']),
            'position': dict(bucket['position']),
            'evidence': dict(bucket['evidence']),
            'position_usable_ratio': round((bucket['position']['visual']
                                            + bucket['position']['estimated']) / frames, 4),
            'error_ratio': round(bucket['estimated'] / frames, 4),
            'scene_measured_ratio': round(bucket['scene_ok'] / frames, 4),
            'estimate_ratio': round(bucket['estimate_ok'] / frames, 4),
            'mean_candidates': round(bucket['candidates'] / frames, 3),
            'error_px': _percentiles(bucket['errors']),
            'ms': _percentiles(bucket['ms']),
            'labelled_frames': bucket['labelled'],
            'misidentified_frames': bucket['misidentified'] if labels else 'not_measured',
            'missed_frames': bucket['missed'] if labels else 'not_measured'}
    report['scenes'] = scenes
    report['notes'] = [
        '误认/漏识别只有提供 --labels 时才有数；数据集没标注时如实记为 not_measured。',
        '数据集 index 不记录小地图置信度与 step：回放按 confidence=1、step=空处理，'
        '因此误差里不含量化项，实际会更大。',
        '阈值仍是待实机标定的初值，本报告只说明管线行为，不当作识别效果结论。']
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--labels', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--mode', choices=('patrol', 'stationary'), default='patrol')
    parser.add_argument('--template-dir', type=Path)
    parser.add_argument('--max-frames', type=int)
    args = parser.parse_args(argv)
    report = replay(args.dataset, mode=args.mode, template_dir=args.template_dir,
                    labels=args.labels, max_frames=args.max_frames)
    document = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(document + '\n', encoding='utf-8')
    print(document)
    return report


if __name__ == '__main__':
    main()
