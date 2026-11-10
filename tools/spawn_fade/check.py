"""离线验证：用灰度归一化相关（带透明掩码的 TM_CCOEFF_NORMED）在淡入期认出刷新的怪。

    python -m tools.spawn_fade.check                    # 默认门槛 0.6/0.7/0.8 对比
    python -m tools.spawn_fade.check --threshold 0.75 --sheet

原理：淡入时画面 ≈ a·怪物 + (1−a)·背景；背景较均匀时这只是对怪物明暗做了线性缩放加平移，
归一化相关（减均值、除方差）对此不敏感，所以淡一些也能给出高分，不需要先记背景。

对每段刷新序列（认出前 1.5 秒到认出后 0.5 秒，刷新点上方含起跳高度）逐帧在整块小图里找最像的
站立/移动/跳跃帧（左右朝向），得到最高分。统计：
- 提前量：连续 ``--confirm`` 帧分数 ≥ 门槛的最早时刻，相对主检测器第一次认出（负数=更早）；
- 误认：认出前超过 1.2 秒、附近没有其他怪的帧里，分数 ≥ 门槛的比例（那时还没开始淡入，应为空画面）。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys

import cv2
import numpy as np

from src.common.config import ROOT

SEQ_ROOT = ROOT/'.runtime'/'shots'/'spawn_seq'
TEMPLATES = ROOT/'data'/'templates'/'mobs'
REPORTS = ROOT/'.runtime'/'reports'/'spawn_fade'
ACTIONS = ('stand', 'move', 'jump')


def load_templates(mob_id):
    meta = json.loads((TEMPLATES/mob_id/'meta.json').read_text(encoding='utf-8'))
    result, seen = [], set()
    for record in meta['frames']:
        if not str(record['action']).startswith(ACTIONS):
            continue
        rgba = cv2.imread(str(TEMPLATES/mob_id/record['file']), cv2.IMREAD_UNCHANGED)
        if rgba is None or rgba.shape[2] != 4 or rgba.tobytes() in seen:
            continue
        seen.add(rgba.tobytes())
        for flip in (False, True):
            pixels = rgba[:, ::-1] if flip else rgba
            gray = cv2.cvtColor(np.ascontiguousarray(pixels[:, :, :3]), cv2.COLOR_BGR2GRAY).astype(np.float32)
            mask = (pixels[:, :, 3] >= 200).astype(np.float32)
            result.append((record['action'], gray, mask))
    return result


def best_score(gray_frame, templates):
    best = (-1., None, None)
    for action, gray, mask in templates:
        if gray.shape[0] > gray_frame.shape[0] or gray.shape[1] > gray_frame.shape[1]:
            continue
        scores = cv2.matchTemplate(gray_frame, gray, cv2.TM_CCOEFF_NORMED, mask=mask)
        scores = np.nan_to_num(scores, nan=-1., posinf=-1., neginf=-1.)
        _, value, _, loc = cv2.minMaxLoc(scores)
        if value > best[0]:
            best = (float(value), action, loc)
    return best


def analyze(folder, templates_cache):
    meta = json.loads((folder/'meta.json').read_text(encoding='utf-8'))
    mob_id = meta.get('spawn_mob_id') or meta['mob_id']
    templates = templates_cache.setdefault(mob_id, load_templates(mob_id))
    rows = []
    for frame in meta['frames']:
        image = cv2.imread(str(folder/frame['file']), cv2.IMREAD_COLOR)
        if image is None:
            continue
        score, action, loc = best_score(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32), templates)
        rows.append({'dt': frame['dt'], 'score': score, 'action': action, 'loc': loc, 'others': bool(frame['mobs'])})
    return meta, rows


def earliest(rows, threshold, confirm):
    run = 0
    for row in rows:
        if row['dt'] > 0.3:
            break
        run = run + 1 if row['score'] >= threshold else 0
        if run >= confirm:
            return row['dt']
    return None


def sheet(folder, rows, path):
    tiles = []
    for row, file in zip(rows, sorted(folder.glob('*.png'))):
        image = cv2.imread(str(file))
        canvas = np.zeros((image.shape[0] + 14, image.shape[1], 3), np.uint8)
        canvas[:image.shape[0]] = image
        cv2.putText(canvas, f"{row['dt']*1000:+.0f} {row['score']:.2f}", (2, image.shape[0] + 11),
                    cv2.FONT_HERSHEY_SIMPLEX, .33, (255, 255, 255), 1, cv2.LINE_AA)
        if abs(row['dt']) < 1e-6:
            cv2.rectangle(canvas, (0, 0), (canvas.shape[1]-1, canvas.shape[0]-1), (0, 0, 255), 1)
        tiles.append(canvas)
    per_row = 10
    blank = np.zeros_like(tiles[0])
    rows_img = [np.hstack(tiles[i:i+per_row] + [blank]*(per_row - len(tiles[i:i+per_row]))) for i in range(0, len(tiles), per_row)]
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), np.vstack(rows_img))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=SEQ_ROOT)
    parser.add_argument('--threshold', type=float, action='append')
    parser.add_argument('--confirm', type=int, default=2, help='连续几帧达到门槛才算认出')
    parser.add_argument('--sheet', action='store_true', help='每段画拼图（帧下标注 相对认出 ms 与分数）')
    args = parser.parse_args(argv)
    folders = sorted(p for p in args.root.glob('*') if (p/'meta.json').is_file())
    if not folders:
        print(f'没有刷新序列：{args.root}（diagnostics.spawn_capture 开启后挂机会自动存）')
        return 1
    cache, results = {}, []
    for folder in folders:
        meta, rows = analyze(folder, cache)
        results.append((folder, meta, rows))
        if args.sheet:
            sheet(folder, rows, REPORTS/f'{folder.name}.png')
    negatives = [r['score'] for _, _, rows in results for r in rows if r['dt'] < -1.2 and not r['others']]
    print(f'{len(results)} 段刷新序列；空画面帧（认出前 >1.2 秒、附近无怪）{len(negatives)} 帧，'
          f'分数 p50 {np.percentile(negatives, 50):.2f} / p95 {np.percentile(negatives, 95):.2f} / 最高 {max(negatives):.2f}'
          if negatives else f'{len(results)} 段刷新序列；没有可用的空画面帧')
    for threshold in args.threshold or [0.6, 0.7, 0.8]:
        leads = [earliest(rows, threshold, args.confirm) for _, _, rows in results]
        got = [v*1000 for v in leads if v is not None]
        false = sum(1 for v in negatives if v >= threshold)
        early = [v for v in got if v < -1]
        line = (f'门槛 {threshold:.2f}：{len(got)}/{len(results)} 段在认出前后 0.3 秒内达标；'
                f'比主检测器更早 {len(early)} 段，提前量中位 {statistics.median(early):.0f}ms' if early else
                f'门槛 {threshold:.2f}：{len(got)}/{len(results)} 段达标；没有比主检测器更早的')
        print(line + f'；空画面误认 {false}/{len(negatives)} 帧')
    if args.sheet:
        print(f'拼图：{REPORTS}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
