"""A7纯离线拟合/验收：四边有效值、施法分组拆分，不读小地图。"""
from __future__ import annotations

import random

import numpy as np


def overlaps(bbox, box):
    x, y, w, h = bbox
    left, right, top, bottom = box
    return x < right and x+w > left and y < bottom and y+h > top


def split_casts(rows, fraction=.7, seed=1007):
    ids = sorted({r['cast_id'] for r in rows})
    random.Random(seed).shuffle(ids)
    n = min(len(ids)-1, max(1, int(len(ids)*fraction))) if len(ids) >= 2 else len(ids)
    return sorted(ids[:n]), sorted(ids[n:])


def censor_cap(rows, cap):
    # 不能先拟合再挑未命中：饱和施法全部负样本预先排除（含范围外）。
    hits = sum(row['hit'] is True for row in rows)
    if hits >= cap:
        for row in rows:
            if row['hit'] is False and 'mob_count_censored' not in row['reasons']:
                row['reasons'].append('mob_count_censored')
    return hits >= cap


def agreement(rows, box):
    if not rows:
        return None
    return sum(overlaps(row['bbox'], box) == row['hit'] for row in rows)/len(rows)


def fit_box(rows, start, radius=80, step=2, passes=12):
    if not rows:
        return {'box': None, 'agreement': None, 'samples': 0}
    if step <= 0 or radius < 0 or passes < 1:
        raise ValueError('搜索参数无效')
    data = np.array([r['bbox'] for r in rows], dtype=float)
    truth = np.array([r['hit'] for r in rows], dtype=bool)
    x, y, w, h = data.T

    def score(box):
        l, r, t, b = box
        if l >= r or t >= b:
            return -1
        return int(np.count_nonzero(((x < r) & (x+w > l) & (y < b) & (y+h > t)) == truth))

    # 每个一维搜索都用固定WZ±80；并列保留离WZ最近的值，避免任意漂移。
    box = list(start)
    for _ in range(passes):
        previous = box[:]
        for edge in range(4):
            candidates = []
            for value in np.arange(start[edge]-radius, start[edge]+radius+step/2, step):
                trial = box[:]
                trial[edge] = float(value)
                candidates.append((score(trial), -abs(value-start[edge]), -value, float(value)))
            box[edge] = max(candidates)[-1]
        if previous == box:
            break
    return {'box': box, 'agreement': score(box)/len(rows), 'samples': len(rows)}


def edge_coverage(rows, box, band=20):
    counts = {e: {'hit': 0, 'miss': 0, 'inside': 0, 'outside': 0}
              for e in ('left', 'right', 'top', 'bottom')}
    if box is None:
        return counts
    left, right, top, bottom = box
    for row in rows:
        x, y, w, h = row['bbox']
        # 判定是框相交：左/上用目标远边，右/下用目标近边。
        distances = {'left': x+w-left, 'right': right-x,
                     'top': y+h-top, 'bottom': bottom-y}
        for edge, distance in distances.items():
            other_axis = (y < bottom and y+h > top) if edge in ('left', 'right') else (x < right and x+w > left)
            if other_axis and abs(distance) <= band:
                counts[edge]['hit' if row['hit'] else 'miss'] += 1
                counts[edge]['inside' if distance > 0 else 'outside'] += 1
    return counts


def review_metrics(review, required=40):
    rows = review.get('samples', [])
    ids = [r['sample_id'] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError('人工抽查sample_id重复')
    reviewed = [r for r in rows if type(r.get('manual_hit')) is bool]
    correct = sum(r['auto_hit'] == r['manual_hit'] for r in reviewed)
    balanced = sum(r.get('auto_hit') is True for r in rows) == required//2 and len(rows) == required
    return {'selected': len(rows), 'reviewed': len(reviewed), 'correct': correct,
            'balanced': balanced,
            'accuracy': correct/len(reviewed) if len(reviewed) == required and balanced else None}


def acceptance(metrics, cfg=None):
    cfg = cfg or {}
    manual = metrics.get('manual', {})
    coverage = metrics.get('edge_coverage', {})
    threshold = max(3, cfg.get('min_edge_each', 3))
    gates = {
        'sample_count': metrics.get('valid_samples', 0) >= max(300, cfg.get('min_samples', 300)),
        'casts_and_stations': metrics.get('valid_casts', 0) >= max(100, cfg.get('min_casts', 100))
            and metrics.get('stations', 0) >= max(3, cfg.get('min_stations', 3)),
        'edge_coverage': all(coverage.get(e, {}).get(k, 0) >= threshold
            for e in ('left', 'right', 'top', 'bottom') for k in ('hit', 'miss')),
        'test_agreement': (metrics.get('test_agreement') or 0) >= max(.9, cfg.get('min_test_agreement', .9)),
        'manual_quality': manual.get('reviewed', 0) >= max(40, cfg.get('review_count', 40))
            and (manual.get('accuracy') or 0) >= max(.95, cfg.get('min_review_accuracy', .95)),
        'delta_curve': metrics.get('delta_ms') is not None and (
            [c.get('delta_ms') for c in metrics.get('delta_curve', []) if isinstance(c, dict)] == [0]
            if cfg.get('delta_ms') == [0] else len(metrics.get('delta_curve', [])) == 6),
        'symmetry': metrics.get('symmetry_difference_px') is not None,
        'sampling': metrics.get('sampling_audited', False),
        'regression': metrics.get('regression_verified', False),
    }
    return {'passed': all(gates.values()), 'gates': gates,
            'failed': [k for k, v in gates.items() if not v]}


def fit_samples(samples, cast_audits, cfg):
    deltas = cfg['delta_ms']
    # 所有δ使用同一批样本，禁止靠删除难例提高某个δ的分数。
    common = [r for r in samples if not r['reasons'] and type(r['hit']) is bool
              and all(str(d) in r['positions'] for d in deltas)]
    train_ids, test_ids = split_casts(common, cfg['train_fraction'], cfg['seed'])
    train_set, test_set = set(train_ids), set(test_ids)
    curves = []
    for delta in deltas:
        rows = [{**s, 'bbox': s['positions'][str(delta)]} for s in common]
        train = [r for r in rows if r['cast_id'] in train_set]
        test = [r for r in rows if r['cast_id'] in test_set]
        fit = fit_box(train, cfg['search_start'], cfg['search_radius_px'],
                      cfg['search_step_px'], cfg['search_passes'])
        curves.append({'delta_ms': delta, 'train_samples': len(train), 'test_samples': len(test),
                       'train_agreement': fit['agreement'], 'box': fit['box'],
                       'test_agreement': agreement(test, fit['box']) if fit['box'] else None})
    selected = max(curves, key=lambda c: (c['train_agreement'] if c['train_agreement'] is not None else -1,
                                         -c['delta_ms']))
    delta, box = selected['delta_ms'], selected['box']
    rows = [{**s, 'bbox': s['positions'][str(delta)]} for s in common]
    symmetry, symmetric = None, False
    raw_box = box[:] if box else None
    if box:
        symmetry = abs(box[0]+box[1])
        if symmetry <= cfg['symmetry_px']:
            radius = (box[1]-box[0])/2
            candidate = [-radius, radius, box[2], box[3]]
            # 对称是模型改变，仍仅比较训练分数；若退化则保留独立四边。
            train = [r for r in rows if r['cast_id'] in train_set]
            if agreement(train, candidate) >= agreement(train, box):
                box, symmetric = candidate, True
    valid_casts = [a for a in cast_audits if not a['reasons'] and a.get('confirmed_cast')]
    contributing = set(train_ids) | set(test_ids)
    metrics = {'total_samples': len(samples), 'valid_samples': len(common),
               'excluded_samples': len(samples)-len(common),
               'exclusion_ratio': 1-len(common)/len(samples) if samples else None,
               'valid_casts': sum(a['cast_id'] in contributing for a in valid_casts),
               'confirmed_casts': len(valid_casts), 'casts_with_valid_samples': len(contributing),
               'stations': len({r['station_id'] for r in common if r['station_id'] is not None}),
               'valid_recordings': sum(not a['reasons'] for a in cast_audits),
               'train_cast_ids': train_ids, 'test_cast_ids': test_ids,
               'delta_curve': curves, 'delta_ms': delta if common else None,
               'box': box, 'independent_box': raw_box,
               'symmetry_difference_px': symmetry, 'symmetric': symmetric,
               'needs_facing': False if symmetric else None,
               'train_agreement': agreement([r for r in rows if r['cast_id'] in train_set], box) if box else None,
               'test_agreement': agreement([r for r in rows if r['cast_id'] in test_set], box) if box else None,
               'edge_coverage': edge_coverage(rows, box, cfg['edge_band_px']),
               'sampling_audited': all('quality' in a for a in cast_audits),
               'regression_verified': False}
    return metrics, rows
