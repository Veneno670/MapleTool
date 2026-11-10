"""从实机留存的无损整帧抽样，识别地图、用当前检测器预标注，写进评测集。

    python -m tools.mob_eval.build                     # 默认三个来源，每张地图最多 80 帧
    python -m tools.mob_eval.build --max-per-map 40 --source .runtime/shots/mob_eval

来源（都是无损 PNG；录像是 JPEG，不能用）：
- .runtime/shots/mob_eval   会话中定时/数量闪变时存的整帧（diagnostics.mob_eval_frames）
- .runtime/shots/stops      停止时的最后一帧
- .runtime/shots/connection 掉线检测截图
已在评测集里的帧跳过；同一地图按时间均匀抽，免得某张图独占。
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import shutil
import sys
import time

import cv2

from src.common.config import ROOT, load_config
from src.minimap.identify import MapIdentifier
from src.minimap.tracker import MinimapParams
from tools.mob_eval import dataset
from tools.mob_eval.detectors import DetectorCache, detector_cfg, map_mob_ids, relaxed_cfg

DEFAULT_SOURCES = ('.runtime/shots/mob_eval', '.runtime/shots/stops', '.runtime/shots/connection')


def label_from(detection, origin):
    return {'mob_id': detection.mob_id, 'bbox': [round(float(v), 1) for v in detection.bbox],
            'state': 'dead' if str(detection.action).startswith('die') else 'alive', 'ignore': False,
            'tags': [], 'from': origin, 'score': round(float(detection.score), 4), 'action': detection.action}


def center_inside(a, b):
    cx, cy = a[0] + a[2]/2, a[1] + a[3]/2
    return b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]


def pre_annotate(image, mob_ids, strict, loose):
    labels = [label_from(d, 'pred') for d in strict.get(mob_ids).detect(image, time.perf_counter())]
    hints = [label_from(d, 'hint') for d in loose.get(mob_ids).detect(image, time.perf_counter())
             if not any(center_inside(d.bbox, l['bbox']) or center_inside(l['bbox'], d.bbox) for l in labels)]
    return labels, hints


def even_sample(items, limit):
    if limit <= 0 or len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(i*step)] for i in range(limit)]


def scan(sources, identifier, threshold, existing):
    """返回 {map_id: [(name, png, meta)]}，按文件名（即时间）排序。"""
    found, skipped = defaultdict(list), defaultdict(int)
    for source in sources:
        source = (ROOT/source) if not Path(source).is_absolute() else Path(source)
        if not source.is_dir():
            continue
        key = source.name
        for png in sorted(source.glob('*.png')):
            name = f'{key}-{png.stem}'
            if name in existing:
                skipped['已在评测集'] += 1
                continue
            meta_path = png.with_suffix('.json')
            meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {}
            image = cv2.imread(str(png), cv2.IMREAD_COLOR)
            if image is None:
                skipped['读不出'] += 1
                continue
            map_id = str(meta.get('map_id') or '')
            if not (ROOT/'data'/'maps'/map_id/'map.json').is_file():
                match = identifier.identify(image)
                map_id = match.map_id if match.map_id and match.score >= threshold else ''
            if not map_id:
                skipped['认不出地图'] += 1
                continue
            found[map_id].append((name, png, meta))
    return found, skipped


def refresh_hints(root, cfg):
    strict_cfg = detector_cfg(cfg)
    loose = DetectorCache(relaxed_cfg(strict_cfg))
    count = 0
    for name in dataset.list_names(root):
        doc = dataset.load(name, root)
        if doc.get('reviewed'):
            continue
        image = cv2.imread(str(dataset.image_path(name, root)), cv2.IMREAD_COLOR)
        found = loose.get(doc['mob_ids']).detect(image, time.perf_counter())
        doc['hints'] = [label_from(d, 'hint') for d in found
                        if not any(center_inside(d.bbox, l['bbox']) or center_inside(l['bbox'], d.bbox)
                                   for l in doc['labels'])]
        dataset.save(doc, root)
        count += 1
    print(f'已重算 {count} 帧的候选')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--source', action='append', help='素材目录，可多次给；默认三个实机截图目录')
    parser.add_argument('--root', type=Path, default=dataset.DEFAULT_ROOT, help='评测集目录')
    parser.add_argument('--max-per-map', type=int, default=80, help='本次每张地图最多新增几帧（0=不限）')
    parser.add_argument('--refresh-hints', action='store_true',
                        help='只给评测集里未审核的帧重算宽松候选（不动标注），不导入新帧')
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.refresh_hints:
        return refresh_hints(args.root, cfg)
    identifier = MapIdentifier(ROOT/'data'/'maps', MinimapParams.from_cfg(cfg['minimap']))
    existing = set(dataset.list_names(args.root))
    found, skipped = scan(args.source or DEFAULT_SOURCES, identifier, float(cfg['minimap']['match_threshold']), existing)
    strict_cfg = detector_cfg(cfg)
    strict, loose = DetectorCache(strict_cfg), DetectorCache(relaxed_cfg(strict_cfg))
    out = dataset.frames_dir(args.root)
    out.mkdir(parents=True, exist_ok=True)
    added = defaultdict(int)
    for map_id, items in sorted(found.items()):
        mob_ids = map_mob_ids(map_id)
        if not mob_ids:
            skipped['地图没有怪'] += len(items)
            continue
        for name, png, meta in even_sample(items, args.max_per_map):
            image = cv2.imread(str(png), cv2.IMREAD_COLOR)
            labels, hints = pre_annotate(image, mob_ids, strict, loose)
            shutil.copyfile(png, out/f'{name}.png')
            dataset.save({'name': name, 'source': str(png.relative_to(ROOT) if png.is_relative_to(ROOT) else png),
                          'map_id': map_id, 'mob_ids': mob_ids, 'reviewed': False, 'tags': [],
                          'labels': labels, 'hints': hints, 'meta': {k: meta.get(k) for k in
                                                                       ('reason', 'mode', 'saved_at', 'feet_screen')
                                                                       if k in meta}}, args.root)
            added[map_id] += 1
        print(f'{map_id}: 新增 {added[map_id]} 帧（候选 {len(items)}），怪物 {",".join(mob_ids)}')
    total = sum(added.values())
    print(f'共新增 {total} 帧 → {out}；跳过 {dict(skipped)}；评测集现有 {len(dataset.list_names(args.root))} 帧')
    return 0


if __name__ == '__main__':
    sys.exit(main())
