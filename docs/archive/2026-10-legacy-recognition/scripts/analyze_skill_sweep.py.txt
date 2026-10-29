"""A7原地采样离线标注、δ/四边拟合、盲审图与验收摘要。

python scripts/analyze_skill_sweep.py --dataset .runtime/datasets/m4/skill-sweep/a7-round3 --out .runtime/m4-work/a7-round3
首跑逐帧检测，后续使用带原始帧/模板/config哈希的缓存；--redetect 强制复检。
人工盲审 review.json 的 manual_hit 默认为null，不能用预测代填。
"""
from __future__ import annotations

import argparse
import copy
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from scripts.exp_skill_sweep import recording_quality
from scripts.skill_sweep_model import acceptance, censor_cap, fit_samples, review_metrics
from src.perception.mobs import MobDetector, iou
from src.player.tracker import SelfTracker


HIT_ACTIONS = ('hit1', 'die1')


def read_mp_value(image_path):
    """读取HUD中MP数值（复用a7_mp_audit.py的逻辑）。"""
    if not image_path or not Path(image_path).exists():
        return None
    try:
        # 加载字形模板（首次调用时缓存）
        if not hasattr(read_mp_value, '_templates'):
            glyph_path = ROOT/'config/a7_mp_glyphs.json'
            if not glyph_path.exists():
                return None
            reference = json.loads(glyph_path.read_text(encoding='utf-8'))
            read_mp_value._templates = {k: np.array(v, bool) for k, v in reference['glyphs'].items()}
            read_mp_value._reference = reference

        image = read_image(image_path)
        if image is None:
            return None

        reference = read_mp_value._reference
        x, y, w, h = reference['crop']
        if image.shape[:2] == (h, w):
            crop = image  # 有roi元数据的实验HUD小序列。
        elif image.shape[0] >= y+h and image.shape[1] >= x+w:
            crop = image[y:y+h, x:x+w]
        else:
            return None
        mask = crop.min(axis=2) > reference['threshold']
        numbers = []
        for start in (reference['current_start'], reference['maximum_start']):
            chars = []
            for i in range(4):
                at = start+reference['digit_step']*i
                glyph = mask[:, at:at+reference['digit_width']]
                matches = [char for char, template in read_mp_value._templates.items()
                          if np.array_equal(glyph, template)]
                if len(matches) != 1:
                    return None
                chars.append(matches[0])
            numbers.append(int(''.join(chars)))
        return numbers  # [当前MP, 最大MP]
    except Exception:
        return None


def confirm_cast_mp(before_path, after_path, expected=40, tolerance=2, max_interval_s=6):
    """通过MP消耗确认施法。"""
    before = read_mp_value(before_path)
    after = read_mp_value(after_path)
    if before is None or after is None:
        return None
    if before[1] != after[1]:  # 最大MP不同，说明截图不匹配
        return None

    # 检查时间戳（如果有meta）
    try:
        before_meta = json.loads(Path(before_path).with_name('before_meta.json').read_text(encoding='utf-8'))
        after_meta = json.loads(Path(after_path).with_name('after_meta.json').read_text(encoding='utf-8'))
        duration = after_meta.get('timestamp', 0) - before_meta.get('timestamp', 0)
        if duration <= 0 or duration > max_interval_s:
            return None
    except FileNotFoundError:
        pass  # 旧数据仅保存在manifest，第四轮每段都有完整时间戳。
    except (ValueError, TypeError):
        return None

    drop = before[0] - after[0]
    return expected - tolerance <= drop <= expected + tolerance


def confirm_cast_hud(directory, key_t, cfg, cost):
    path = Path(directory)/'hud.json'
    if not path.exists():
        return None
    sequence = json.loads(path.read_text(encoding='utf-8'))
    reference = json.loads((ROOT/'config/a7_mp_glyphs.json').read_text(encoding='utf-8'))
    if sequence['roi'] != reference['crop']:
        return None
    frames = sequence['frames']
    pre = [f for f in frames if key_t-cfg['stationary_ms']/1000 <= f['t'] < key_t]
    post = [f for f in frames if key_t <= f['t'] <= key_t+cfg['hit_window_ms']/1000]
    if not pre:
        return None
    before = max(pre, key=lambda f: f['t'])
    value = read_mp_value(Path(directory)/before['file'])
    if value is None:
        return None
    for after in sorted(post, key=lambda f: f['t']):
        other = read_mp_value(Path(directory)/after['file'])
        if other and value[1] == other[1] and abs(value[0]-other[0]-cost) <= cfg.get('mp_tolerance', 2):
            return {'before': {**before, 'mp': value}, 'after': {**after, 'mp': other}, 'drop': value[0]-other[0]}
    return None


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def read_image(path):
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f'不能读取原始帧: {path}')
    return image


def save_image(path, image):
    ok, buffer = cv2.imencode('.png', image)
    if not ok:
        raise ValueError('不能编码盲审图')
    buffer.tofile(str(path))


def associate(previous, detections, minimum, margin):
    """同种类IoU贪心配对；双向近似平局的身份保守标记不确定。"""
    pairs = [(iou(old['bbox'], new['bbox']), pi, ni)
             for pi, old in enumerate(previous) if old is not None
             for ni, new in enumerate(detections) if old['mob_id'] == new['mob_id']
             and iou(old['bbox'], new['bbox']) >= minimum]
    ambiguous = set()
    for pi in range(len(previous)):
        scores = sorted([s for s, p, _ in pairs if p == pi], reverse=True)
        if len(scores) > 1 and scores[0]-scores[1] < margin:
            ambiguous.add(pi)
    for ni in range(len(detections)):
        rivals = sorted([(s, p) for s, p, n in pairs if n == ni], reverse=True)
        if len(rivals) > 1 and rivals[0][0]-rivals[1][0] < margin:
            ambiguous.update(p for _, p in rivals[:2])
    used_old, used_new, matches = set(), set(), {}
    for score, pi, ni in sorted(pairs, reverse=True):
        if pi not in used_old and ni not in used_new:
            used_old.add(pi)
            used_new.add(ni)
            matches[pi] = detections[ni]
    return matches, ambiguous


def longest_missing(values):
    maximum = current = 0
    for value in values:
        current = current+1 if value is None else 0
        maximum = max(maximum, current)
    return maximum


def annotate_cast(cast_id, station_id, frames, key_t, cfg, cap, directory=None, mp_cost=40):
    pre = [i for i, f in enumerate(frames) if key_t-cfg['stationary_ms']/1000 <= f['t'] < key_t]
    post = [i for i, f in enumerate(frames) if key_t <= f['t'] <= key_t+cfg['hit_window_ms']/1000]
    audit = {'cast_id': cast_id, 'station_id': station_id, 'reasons': [], 'key_t': key_t,
             'confirmed_cast': False}
    if not pre:
        audit['reasons'].append('missing_pre_frames')
        return [], audit
    ref = pre[-1]
    feet = [frames[i]['self'].get('feet_screen') for i in pre]
    observed = [f for f in feet if f is not None]
    if len(observed) < 3 or longest_missing(feet) >= cfg['missing_frames']:
        audit['reasons'].append('player_pre_missing')
    if frames[pre[0]]['t'] > key_t-cfg['stationary_ms']/1000+cfg['position_tolerance_ms']/1000:
        audit['reasons'].append('pre_window_short')
    if observed and max(math.dist(a, b) for a in observed for b in observed) >= cfg['stationary_px']:
        audit['reasons'].append('player_not_stationary')
    if not post or frames[post[-1]]['t'] < key_t+(cfg['hit_window_ms']-cfg['position_tolerance_ms'])/1000:
        audit['reasons'].append('post_window_short')
    initial = frames[ref]['detections']
    tracks = [{ref: detection} for detection in initial]
    ambiguous_tracks = set()
    for indexes in (list(reversed(pre[:-1])), post):
        last = initial[:]
        misses = [0]*len(initial)
        for index in indexes:
            matches, ambiguous = associate(last, frames[index]['detections'],
                                           cfg['track_min_iou'], cfg['track_ambiguity_margin'])
            ambiguous_tracks.update(ambiguous)
            for target in range(len(initial)):
                match = matches.get(target)
                tracks[target][index] = match
                if match is not None:
                    last[target], misses[target] = match, 0
                else:
                    misses[target] += 1
                    if misses[target] >= cfg['missing_frames']:
                        last[target] = None  # 不跨长遮挡跳接另一个同种个体。
    samples = []
    for target, detection in enumerate(initial):
        track = tracks[target]
        reasons = audit['reasons'][:]
        prior = [track.get(i) for i in pre]
        if detection['action'].startswith('die'):
            reasons.append('preexisting_death')
        if any(d and d['action'] in HIT_ACTIONS for d in prior):
            reasons.append('preexisting_hit')
        if longest_missing(prior) >= cfg['missing_frames']:
            reasons.append('pre_missing')
        if target in ambiguous_tracks:
            reasons.append('identity_ambiguous')
        evidence_index = next((i for i in post if track.get(i) is not None
                               and track[i]['action'] in HIT_ACTIONS), None)
        # 已出现hit/die后终止活体完整性判断，死亡自然消失不是负样本。
        observation_end = post if evidence_index is None else [i for i in post if i <= evidence_index]
        missing = longest_missing([track.get(i) for i in observation_end])
        if missing >= cfg['missing_frames']:
            reasons.append('post_missing')
        hit = True if evidence_index is not None else (None if missing >= cfg['missing_frames'] else False)
        positions, position_frames = {}, {}
        for delta in cfg['delta_ms']:
            if delta == 0:
                candidates = [ref]  # 按键前最后一帧；不会误用按键后帧。
            else:
                candidates = [i for i in post if track.get(i) is not None and frames[i]['self'].get('feet_screen') is not None]
            nearest = min(candidates, key=lambda i: (abs(frames[i]['t']-key_t-delta/1000), frames[i]['t'])) if candidates else None
            if nearest is None or abs(frames[nearest]['t']-key_t-delta/1000)*1000 > cfg['position_tolerance_ms']:
                continue
            same_feet = frames[nearest]['self'].get('feet_screen')
            mob = track.get(nearest)
            if same_feet is None or mob is None:
                continue
            x, y, w, h = mob['bbox']
            positions[str(delta)] = [x-same_feet[0], y-same_feet[1], w, h]
            position_frames[str(delta)] = {'file': frames[nearest]['file'], 't': frames[nearest]['t'],
                                           'bbox': mob['bbox'], 'feet': same_feet}
        if len(positions) != len(cfg['delta_ms']):
            reasons.append('delta_position_missing')
        evidence = None if evidence_index is None else {'file': frames[evidence_index]['file'],
            't': frames[evidence_index]['t'], **track[evidence_index]}
        samples.append({'sample_id': f'{cast_id}/m{target:03d}', 'cast_id': cast_id,
                        'station_id': station_id, 'mob_id': detection['mob_id'],
                        'before_file': frames[ref]['file'], 'before_bbox': detection['bbox'],
                        'before_feet': frames[ref]['self'].get('feet_screen'),
                        'hit': hit, 'confidence': min([d['score'] for d in track.values() if d] or [0]),
                        'hit_evidence': evidence, 'positions': positions, 'position_frames': position_frames,
                        'track': [{'file': frames[i]['file'], 't': frames[i]['t'], 'detection': d}
                                  for i, d in sorted(track.items())],
                        'reasons': list(dict.fromkeys(reasons))})
    audit['saturated'] = censor_cap(samples, cap)
    audit['targets'] = len(initial)
    audit['hit_targets'] = sum(s['hit'] is True for s in samples)
    if audit['hit_targets'] > cap:
        # 大于6说明归因/身份存在污染，不能把明显异常的施法当作有效样本。
        audit['reasons'].append('hit_count_exceeds_cap')
        for sample in samples:
            sample['reasons'].append('hit_count_exceeds_cap')

    # 施法确认：MP消耗 或 至少一只怪受击（旧规则）
    mp_result = None if directory is None else confirm_cast_mp(
        Path(directory)/'before.png', Path(directory)/'after.png', expected=mp_cost,
        tolerance=cfg.get('mp_tolerance', 2), max_interval_s=cfg.get('mp_max_interval_s', 6))
    mp_confirmed = mp_result is True
    hud_evidence = None if directory is None else confirm_cast_hud(directory, key_t, cfg, mp_cost)
    mp_confirmed = mp_confirmed or hud_evidence is not None
    audit['mp_evidence_source'] = 'hud_sequence' if hud_evidence else ('before_after' if mp_result is True else None)
    audit['mp_hud_evidence'] = hud_evidence
    audit['mp_confirmation'] = 'confirmed' if mp_confirmed else ('no_matching_cost' if mp_result is False else 'unreadable')
    if directory is not None:
        audit['mp_before'] = read_mp_value(Path(directory)/'before.png')
        audit['mp_after'] = read_mp_value(Path(directory)/'after.png')
        audit['mp_drop'] = (audit['mp_before'][0]-audit['mp_after'][0]
                            if audit['mp_before'] and audit['mp_after'] else None)

    hit_confirmed = not audit['reasons'] and any(s['hit'] is True and not any(
        reason in s['reasons'] for reason in ('preexisting_hit', 'preexisting_death',
            'identity_ambiguous', 'pre_missing', 'post_missing')) for s in samples)

    audit['confirmed_cast'] = mp_confirmed or hit_confirmed
    audit['confirmation_source'] = 'mp' if mp_confirmed else ('hit' if hit_confirmed else None)
    if not audit['confirmed_cast']:
        for sample in samples:
            sample['reasons'].append('cast_not_confirmed')
    return samples, audit


def asset_fingerprint():
    digest = hashlib.sha256()
    for path in sorted((ROOT/'data/templates').rglob('*')):
        if path.is_file():
            digest.update(path.relative_to(ROOT).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def detect_cast(directory, meta, cfg, detector):
    pcfg = cfg['perception']
    player = SelfTracker(ROOT/cfg['character']['template_dir'], pcfg['self_tracking'],
                          float(pcfg.get('screen_to_world', 1.)), pcfg.get('exclude', []))
    fw, fh = cfg['window']['client_size']
    x, y, w, h = meta['roi']
    rows = []
    for frame in meta['frames']:
        crop = read_image(directory/'frames'/frame['file'])
        if crop.shape[:2] != (h, w):
            raise ValueError('帧尺寸与ROI元数据不一致')
        # ROI嵌回Client Area，A5搜索区域/固定UI屏蔽/脚底搜索不改变。
        image = np.zeros((fh, fw, 3), np.uint8)
        image[y:y+h, x:x+w] = crop
        # 逐帧独立定位（离线分析，不需要跨帧身份）：唯一强整牌名字的脚底
        found = player.locate_once(image)
        detections = detector.detect(image, frame['t'])
        rows.append({'file': frame['file'], 't': frame['t'],
                     'self': {'feet_screen': list(found[0]) if found else None,
                              'nametag_box': list(found[1]) if found else None},
                     'detections': [{'mob_id': d.mob_id, 'bbox': list(d.bbox), 'score': d.score,
                                     'action': d.action} for d in detections]})
    return rows


def crop_review(sample, cast_directory, meta, out, ordinal):
    """盲审图不显示自动标签；原图偏移严格减去ROI原点。"""
    target_times = [.25, .45, .55, .65, .85, 1.0]
    track = sample['track']
    reference = next(r for r in track if r['file'] == sample['before_file'])
    key_t = meta['key_events'][next(i for i, e in enumerate(meta['key_events']) if e['key'] == 'attack' and e['down'])]['t']
    chosen = [reference]
    for delay in target_times:
        available = [r for r in track if r['t'] >= key_t]
        if available:
            chosen.append(min(available, key=lambda r: abs(r['t']-key_t-delay)))
    roi_x, roi_y, _, _ = meta['roi']
    # 同一个固定空间裁剪覆盖移动/头顶伤害；无检出帧也能独立查看。
    boxes = [r['detection']['bbox'] for r in track if r['detection']]
    bx = math.floor(min(b[0] for b in boxes)-45-roi_x)
    by = math.floor(min(b[1] for b in boxes)-100-roi_y)
    ex = math.ceil(max(b[0]+b[2] for b in boxes)+45-roi_x)
    ey = math.ceil(max(b[1]+b[3] for b in boxes)+25-roi_y)
    tiles = []
    for item in chosen:
        frame = read_image(cast_directory/'frames'/item['file'])
        if item is reference:
            x, y, w, h = sample['before_bbox']
            cv2.rectangle(frame, (round(x-roi_x), round(y-roi_y)),
                          (round(x+w-roi_x), round(y+h-roi_y)), (255, 180, 0), 1)
        tile = frame[max(0, by):min(ey, frame.shape[0]), max(0, bx):min(ex, frame.shape[1])]
        if tile.size == 0:
            continue
        canvas = np.full((240, 210, 3), 35, np.uint8)
        scale = min(200/tile.shape[1], 205/tile.shape[0], 1.5)
        tile = cv2.resize(tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        canvas[30:30+tile.shape[0], 5:5+tile.shape[1]] = tile
        cv2.putText(canvas, f'{item["t"]-key_t:+.3f}s', (5, 20), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
        tiles.append(canvas)
    image_path = out/'review'/f'{ordinal:02d}.png'
    image_path.parent.mkdir(parents=True, exist_ok=True)
    save_image(image_path, np.hstack(tiles))
    return str(image_path.resolve())


def select_review(rows, metrics, cfg):
    required = cfg['review_count']
    rng = random.Random(cfg['seed'])
    chosen = []
    # 每类优先随机取一半边界例，再从其余随机补齐；从不按预测正确与否选。
    for hit in (True, False):
        pool = [r for r in rows if r['hit'] is hit]
        rng.shuffle(pool)
        boundary = []
        if metrics['box']:
            l, right, t, b = metrics['box']
            boundary = [r for r in pool if min(abs(r['bbox'][0]+r['bbox'][2]-l),
                abs(r['bbox'][0]-right), abs(r['bbox'][1]+r['bbox'][3]-t),
                abs(r['bbox'][1]-b)) <= cfg['edge_band_px']]
        subset = boundary[:required//4]
        chosen.extend((subset+[r for r in pool if r not in subset])[:required//2])
    rng.shuffle(chosen)
    return chosen


def label_review_candidates(samples, delta):
    # 人工审查检验受击标签，不要求后续所有δ位置齐全；仍排除身份/遮挡等标签不确定。
    # 此集合只供质量审查，不回流拟合集或提高有效样本计数。
    return [{**s, 'bbox': s['positions'].get(str(delta), s['positions']['0'])}
            for s in samples if type(s['hit']) is bool and '0' in s['positions']
            and not (set(s['reasons'])-{'delta_position_missing'})]


def review_expected(chosen, locations):
    expected = []
    for sample in chosen:
        directory, meta = locations[sample['cast_id']]
        digest = hashlib.sha256(json.dumps({'sample': sample, 'meta': meta}, sort_keys=True).encode())
        for frame in meta['frames']:
            digest.update((directory/'frames'/frame['file']).read_bytes())
        expected.append({'sample_id': sample['sample_id'], 'evidence_sha256': digest.hexdigest()})
    return expected


def validate_review(review, expected):
    observed = [{k: row.get(k) for k in ('sample_id', 'evidence_sha256')} for row in review['samples']]
    if observed != expected:
        raise ValueError('人工抽查名单/顺序/原始证据发生变化，不能计分')
    if any('auto_hit' in row for row in review['samples']):
        raise ValueError('盲审文件不得显示自动标签')


def prepare_review(chosen, expected, locations, out, cfg):
    entries = []
    for ordinal, sample in enumerate(chosen):
        directory, meta = locations[sample['cast_id']]
        image_path = crop_review(sample, directory, meta, out, ordinal)
        entries.append({**expected[ordinal], 'manual_hit': None, 'note': '', 'image': image_path})
    review = {'seed': cfg['seed'], 'selection': 'balanced_random_with_boundary_priority',
              'instructions': '查看未显示自动标签的before/after图，独立看伤害和受击/死亡；不确定保持null。',
              'samples': entries}
    write_json(out/'review.json', review)
    return review


def recording_identity(meta):
    identity = {'roi': meta['roi'], 'keys': meta['key_events'],
                'frames': [(f['t'], f['frame_id']) for f in meta['frames']]}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def physical_station(entry, stations, separation):
    pose = entry.get('pose_before') or {}
    if not pose.get('ok') or pose.get('platform') is None:
        return None
    point = (float(pose['x']), float(pose['feet_y']))
    for i, old in enumerate(stations):
        if math.dist(point, old) < separation:
            return f'physical-{i:02d}'
    stations.append(point)
    return f'physical-{len(stations)-1:02d}'


def selected_station(entry, key, anchors, stations, separation):
    """Contact knockback may move a stationary player; it cannot manufacture new selected stands."""
    pose = entry.get('pose_before') or {}
    if not pose.get('ok') or pose.get('platform') is None:
        return None, None
    point = (float(pose['x']), float(pose['feet_y']))
    target = (entry.get('task') or {}).get('target_pose')
    if target is not None:
        # 主动采集计所选目的地；碰撞漂移不能制造新的区域。
        displacement = math.dist(point, target[:2])
        intended = {'pose_before': {'ok': True, 'x': target[0], 'feet_y': target[1], 'platform': target[2]}}
        return (physical_station(intended, stations, separation) if displacement < separation else None), displacement
    if key not in anchors:
        anchors[key] = (point, physical_station(entry, stations, separation))
    anchor, station = anchors[key]
    displacement = math.dist(point, anchor)
    return (station if displacement < separation else None), displacement


def verify_regression(cfg, out):
    """实际运行全量pytest，并与A5已通过提交的感知配置逐项比对。"""
    import yaml
    baseline = subprocess.run(['git', 'show', '834b8a6:config/default.yaml'], cwd=ROOT,
                              capture_output=True, text=True, encoding='utf-8', check=True)
    expected = yaml.safe_load(baseline.stdout)['perception']
    current = yaml.safe_load((ROOT/'config/default.yaml').read_text(encoding='utf-8'))['perception']
    # Agent-1新增禁用的OpenCL开关与A5的纯CPU缺省等价；开启则仍判回归失败。
    expected.setdefault('mobs', {}).setdefault('enable_opencl', False)
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q'], cwd=ROOT,
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
    (out/'pytest.txt').write_text(result.stdout+result.stderr, encoding='utf-8')
    count = re.search(r'(\d+) passed', result.stdout)
    evidence = {'command': f'{sys.executable} -m pytest -q', 'exit_code': result.returncode,
                'passed': int(count[1]) if count else 0, 'a5_baseline_commit': '834b8a6',
                'a5_config_unchanged': current == expected == cfg['perception']}
    write_json(out/'regression.json', evidence)
    return result.returncode == 0 and count is not None and evidence['a5_config_unchanged']


def analysis_config(cfg):
    """Only acquisition waiting time may differ; every analysis threshold remains frozen."""
    normalized = copy.deepcopy(cfg)
    normalized['skill_sweep'].pop('interval_s', None)
    normalized['skill_sweep'].setdefault('station_separation_px', 64)
    return normalized


def analyze(datasets, out, redetect=False, review_path=None, verify=False, finalize=False, quick=False):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    paths = [Path(d).resolve() for d in datasets]
    if len(set(paths)) != len(paths) or len({p.name for p in paths}) != len(paths):
        raise ValueError('数据集重复或目录名称冲突')
    manifests = [(d, json.loads((d/'manifest.json').read_text(encoding='utf-8'))) for d in paths]
    cfg = manifests[0][1]['config']
    sweep = cfg['skill_sweep']
    for _, manifest in manifests:
        if analysis_config(manifest['config']) != analysis_config(cfg):
            raise ValueError('不同预注册配置的数据不能拼接；请分开报告')
    cv2.setNumThreads(cfg['perception']['opencv_threads'])
    map_doc = json.loads((ROOT/'data/maps'/cfg['bot']['map_id']/'map.json').read_text(encoding='utf-8'))
    mob_ids = sorted({str(l['id']).zfill(7) for l in map_doc['life'] if l['type'] == 'm'})
    detector = MobDetector(ROOT/'data/templates/mobs', mob_ids,
                           {**cfg['perception']['mobs'], 'exclude': cfg['perception']['exclude']})
    if detector.last_error:
        raise ValueError('检测模板初始化失败: '+detector.last_error)
    assets = asset_fingerprint()
    detector_source = hashlib.sha256(b''.join((ROOT/p).read_bytes() for p in (
        'src/perception/mobs.py', 'src/player/tracker.py', 'src/player/contract.py'))).hexdigest()
    samples, audits, locations = [], [], {}
    seen_recordings, stations = set(), []
    station_map = {}
    for dataset, manifest in manifests:
        for entry in manifest['casts']:
            cast_id = f'{dataset.name}/{entry["cast_id"]}'
            directory = dataset/entry['dir']
            meta = json.loads((directory/'meta.json').read_text(encoding='utf-8'))
            identity = recording_identity(meta)
            if identity in seen_recordings:
                raise ValueError('重复的实机录像，禁止跨训练/测试重复使用: '+cast_id)
            seen_recordings.add(identity)
            quality = recording_quality(meta, sweep['min_saved_fps'])
            events = [e for e in meta['key_events'] if e['key'] == 'attack' and e['down']]
            station_key = (dataset.name, entry['station_id'])
            station, displacement = selected_station(entry, station_key, station_map, stations,
                                                       sweep.get('station_separation_px', 64))
            if not quality['accepted'] or len(events) != 1 or (meta.get('result') or {}).get('error'):
                audits.append({'cast_id': cast_id, 'station_id': station, 'quality': quality,
                               'station_displacement_px': displacement,
                               'reasons': ['bad_recording_or_key_events']})
                continue
            digest = hashlib.sha256(json.dumps({'meta': meta, 'cfg': cfg['perception'],
                'assets': assets, 'detector_source': detector_source}, sort_keys=True).encode())
            for frame in meta['frames']:
                digest.update((directory/'frames'/frame['file']).read_bytes())
            fingerprint = digest.hexdigest()
            cache_path = out/'detections'/dataset.name/(entry['cast_id']+'.json')
            cached = json.loads(cache_path.read_text(encoding='utf-8')) if cache_path.exists() and not redetect else {}
            if cached.get('fingerprint') == fingerprint:
                frames = cached['frames']
            else:
                frames = detect_cast(directory, meta, cfg, detector)
                write_json(cache_path, {'fingerprint': fingerprint, 'frames': frames})
            labelled, audit = annotate_cast(cast_id, station, frames, events[0]['t'], sweep,
                cfg['skills']['thunderbolt']['mob_count'], directory, cfg['skills']['thunderbolt']['mp_cost'])
            audit.update({'quality': quality, 'directory': str(directory.resolve()), 'platform': entry['platform'],
                          'station_displacement_px': displacement})
            samples.extend(labelled)
            audits.append(audit)
            locations[cast_id] = directory, meta
            if not quick:
                print(json.dumps({'cast': cast_id, 'samples': len(labelled),
                    'eligible': sum(not s['reasons'] for s in labelled), 'reasons': audit['reasons']}, ensure_ascii=False), flush=True)
    metrics, rows = fit_samples(samples, audits, sweep)
    metrics['exclusion_reasons'] = dict(Counter(reason for s in samples for reason in s['reasons']))
    metrics['cast_exclusion_reasons'] = dict(Counter(reason for a in audits for reason in a['reasons']))
    metrics['recorded_casts'] = len(audits)
    metrics['empty_casts'] = sum(a.get('targets') == 0 for a in audits)
    metrics['mp_confirmed_casts'] = sum(a.get('mp_confirmation') == 'confirmed' for a in audits)
    metrics['mp_confirmation_ratio'] = metrics['mp_confirmed_casts']/len(audits) if audits else None
    metrics['valid_hits'] = sum(r['hit'] is True for r in rows)
    metrics['valid_misses'] = sum(r['hit'] is False for r in rows)
    metrics['saved_fps'] = {'min': min((a['quality']['saved_fps'] for a in audits), default=None),
        'max': max((a['quality']['saved_fps'] for a in audits), default=None),
        'rejected_recordings': sum(not a['quality']['accepted'] for a in audits)}
    metrics['position_policy'] = 'pre_key_last_frame_delta_0' if sweep['delta_ms'] == [0] else 'legacy_multi_delta'
    metrics['raw_config_sha256'] = manifests[0][1]['default_config_sha256']
    metrics['acquisition_intervals_s'] = {d.name: m['config']['skill_sweep']['interval_s']
                                         for d, m in manifests}
    metrics['assets_sha256'] = assets
    metrics['mp_glyphs_sha256'] = hashlib.sha256((ROOT/'config/a7_mp_glyphs.json').read_bytes()).hexdigest()
    metrics['analysis_source_sha256'] = hashlib.sha256(b''.join((ROOT/p).read_bytes() for p in (
        'scripts/analyze_skill_sweep.py', 'scripts/skill_sweep_model.py'))).hexdigest()
    metrics['station_positions'] = stations
    metrics['collection_complete'] = all(m['complete'] for _, m in manifests)
    metrics['analysis_finalized'] = metrics['collection_complete'] or finalize
    metrics['detector_config_sha256'] = hashlib.sha256(json.dumps(cfg['perception'], sort_keys=True).encode()).hexdigest()
    review_pool = label_review_candidates(samples, metrics['delta_ms'])
    metrics['label_review_pool'] = len(review_pool)
    chosen = [] if quick else select_review(review_pool, metrics, sweep)
    expected = [] if quick else review_expected(chosen, locations)
    if quick or not metrics['analysis_finalized']:
        review = {'samples': []}  # 录制未结束时只做进度分析，不提前冻结抽查集合。
    elif review_path:
        review = json.loads(Path(review_path).read_text(encoding='utf-8'))
        validate_review(review, expected)
    elif (out/'review.json').exists():
        review = json.loads((out/'review.json').read_text(encoding='utf-8'))
        validate_review(review, expected)
    else:
        review = prepare_review(chosen, expected, locations, out, sweep)
    known = {s['sample_id']: s['hit'] for s in review_pool}
    scoring = {'samples': [{**r, 'auto_hit': known[r['sample_id']]} for r in review['samples']]}
    metrics['manual'] = review_metrics(scoring, sweep['review_count'])
    if verify:
        metrics['regression_verified'] = verify_regression(cfg, out)
    metrics['acceptance'] = acceptance(metrics, sweep)
    write_json(out/'samples.json', {'samples': samples})
    write_json(out/'casts.json', {'casts': audits})
    write_json(out/'summary.json', metrics)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return metrics


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', nargs='+', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--redetect', action='store_true')
    parser.add_argument('--review', type=Path)
    parser.add_argument('--verify', action='store_true', help='实际运行全量pytest并核对A5配置')
    parser.add_argument('--finalize', action='store_true', help='为已停止的部分数据集冻结人工抽查，不改录制完成状态')
    parser.add_argument('--quick', action='store_true', help='只输出一个JSON摘要，不冻结盲审名单')
    args = parser.parse_args()
    analyze(args.dataset, args.out, args.redetect, args.review, args.verify, args.finalize, args.quick)
