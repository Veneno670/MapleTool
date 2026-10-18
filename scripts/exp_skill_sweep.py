"""A7 原地被动采样：有限站位/施法，不按怪物边界走位。

python scripts/exp_skill_sweep.py --stations 19 39 50 --count 36
原始录像复制进 .runtime/datasets/m4/skill-sweep，免受experiments轮转清理。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.bridge import call
from scripts.collect_frames import coherent_frame
from scripts.exp_skill_box import sampling_summary
from src.common.config import load_config


def recording_quality(meta, minimum=20):
    summary = sampling_summary(meta)
    return {**summary, 'accepted': summary['saved_fps'] >= minimum
            and summary['at_least_20fps']}


def request(method, path, body=None, timeout=60, error_destination=None):
    code, raw, _ = call(method, path, body, timeout=timeout)
    value = json.loads(raw)
    if code != 200 or value.get('result', {}).get('error'):
        if error_destination is not None and value.get('dir'):
            source = Path(value['dir'])
            shutil.copytree(source, Path(error_destination)/source.name, dirs_exist_ok=True)
        raise RuntimeError(f'{path} HTTP {code}: {value}')
    return value


def ready():
    state = request('GET', '/status')
    if not state.get('allowed') or not (state.get('window') or {}).get('foreground'):
        raise RuntimeError('采样要求允许控制且游戏保持前台')
    if (state.get('input') or {}).get('active'):
        raise RuntimeError('检测到已有按键，停止采样')
    return state


def roi_at(feet, size, frame_size):
    fw, fh = frame_size
    w, h = size
    if w > fw or h > fh or min(w, h) <= 0:
        raise ValueError('ROI尺寸无效')
    return [int(max(0, min(fw-w, feet[0]-w/2))),
            int(max(0, min(fh-h, feet[1]-h/2))), w, h]


def collect(stations, count, out=None, navigate=True, target_x=None, interval_s=None, hold_anchor=False):
    if not 1 <= count <= 100 or not 1 <= len(stations) <= 8:
        raise ValueError('有限实验：每站1~100次，最多8站')
    if not navigate and len(stations) != 1:
        raise ValueError('--current只能表示一个当前实机站位')
    cfg = load_config()
    sweep = cfg['skill_sweep']
    if interval_s is not None:
        if not 1.2 <= interval_s <= 120:
            raise ValueError('施法间隔须在1.2~120秒内')
        sweep['interval_s'] = float(interval_s)  # 实际采集参数仍在首键前冻结，不改分析门限。
    out = Path(out or ROOT/'.runtime/datasets/m4/skill-sweep'/datetime.now().strftime('%Y%m%d-%H%M%S'))
    out.mkdir(parents=True, exist_ok=False)
    manifest = {'schema_version': 1, 'created': datetime.now().isoformat(),
                'count_unit': 'attack_key_attempts',
                'config': cfg, 'default_config_sha256': hashlib.sha256(
                    (ROOT/'config/default.yaml').read_bytes()).hexdigest(),
                'requested_stations': stations, 'count_per_station': count,
                'requested_x': target_x, 'hold_anchor': hold_anchor, 'anchor_recoveries': [],
                'cap_policy': 'exclude_all_saturated_cast_negatives_before_fit',
                'casts': [], 'complete': False}

    def save():
        (out/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

    save()  # 在第一帧/第一个按键前冻结门限和排除规则。
    last_key = None
    try:
        for station_no, platform in enumerate(stations):
            ready()
            if navigate:
                nav = request('POST', '/navigate', {'platform': platform, 'x': target_x}, timeout=300)
                (out/f'navigation-{station_no}.json').write_text(json.dumps(nav, ensure_ascii=False, indent=2), encoding='utf-8')
                if nav.get('ok') is not True:
                    raise RuntimeError(f'导航失败: {nav}')
                # 接口可能以200返回导航失败，实际平台再核对。
            time.sleep(sweep['settle_s'])
            state = ready()
            if navigate and (state.get('pose') or {}).get('platform') != platform:
                raise RuntimeError(f'未到指定站位P{platform}')
            anchor = state.get('pose') or {}
            if hold_anchor and (not anchor.get('ok') or anchor.get('platform') != platform):
                raise RuntimeError('固定站位实验需要有效平台Pose')
            for ordinal in range(count):
                for retry in range(sweep['max_retries']+1):
                    if last_key is not None:
                        time.sleep(max(0, sweep['interval_s']-(time.perf_counter()-last_key)))
                    state = ready()
                    if hold_anchor:
                        pose = state.get('pose') or {}
                        # 成功导航后的碰撞可再次推离；只为返回原站位有限重试。
                        for recovery_attempt in range(sweep['max_retries']+1):
                            same_platform = pose.get('ok') and pose.get('platform') == platform
                            displaced = not pose.get('ok') or math.dist(
                                (pose['x'], pose['feet_y']), (anchor['x'], anchor['feet_y'])) >= sweep['station_separation_px']
                            if same_platform and not displaced:
                                break
                            endpoint = '/walk_to' if same_platform else '/navigate'
                            body = {'x': anchor['x']} if same_platform else {'platform': platform, 'x': anchor['x']}
                            recovery = request('POST', endpoint, body, timeout=300)
                            manifest['anchor_recoveries'].append({'station_id': f's{station_no:02d}',
                                'ordinal': ordinal, 'retry': retry, 'recovery_attempt': recovery_attempt,
                                'before_pose': pose, 'result': recovery})
                            save()
                            if recovery.get('ok') is not True:
                                raise RuntimeError(f'固定站位恢复失败: {recovery}')
                            time.sleep(sweep['settle_s'])
                            state = ready()
                            restored = state.get('pose') or {}
                            manifest['anchor_recoveries'][-1]['restored_pose'] = restored
                            save()
                            if restored.get('ok') and restored.get('platform') == platform and math.dist(
                                (restored['x'], restored['feet_y']), (anchor['x'], anchor['feet_y'])) < sweep['station_separation_px']:
                                break
                            pose = restored
                        else:
                            raise RuntimeError('未能返回固定站位，停止采样')
                    # 使用同帧截图直接定位脚底；不依赖过期的/perception快照。
                    png, before = coherent_frame()
                    import cv2
                    import numpy as np
                    from src.player.contract import TrackingContext
                    from src.player.tracker import SelfTracker
                    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
                    pcfg = cfg['perception']
                    player = SelfTracker(ROOT/cfg['character']['template_dir'], pcfg['self_tracking'],
                                         float(pcfg.get('screen_to_world', 1.)), pcfg.get('exclude', []))
                    state = player.update(image, None, TrackingContext('patrol', 0), before['timestamp'], 0)
                    if state.position not in ('visual', 'estimated') or state.feet_screen is None:
                        raise RuntimeError('施法前同帧脚底未检出，停止以便核对')
                    roi = roi_at(state.feet_screen, sweep['roi_size'], (image.shape[1], image.shape[0]))
                    cast_id = f's{station_no:02d}-c{ordinal:03d}-r{retry}'
                    result = request('POST', '/experiment', {
                        'steps': [{'tap': 'attack', 'ms': sweep['attack_ms']}],
                        'pre_ms': sweep['pre_ms'], 'post_ms': sweep['post_ms'],
                        'fps': sweep['fps'], 'roi': roi, 'label': 'a7-sweep-'+cast_id}, timeout=30,
                        error_destination=out/'failed-recordings')
                    source = Path(result['dir'])
                    destination = out/cast_id
                    shutil.copytree(source, destination)
                    (destination/'before.png').write_bytes(png)
                    after_png, after = coherent_frame()
                    (destination/'after.png').write_bytes(after_png)  # 保留完整UI，供独立核对MP与实际施法。
                    meta = json.loads((destination/'meta.json').read_text(encoding='utf-8'))
                    keys = [e['t'] for e in meta['key_events'] if e['key'] == 'attack' and e['down']]
                    if len(keys) != 1:
                        raise RuntimeError('录像不是恰好一次攻击down')
                    last_key = keys[0]
                    entry = {'cast_id': cast_id, 'station_id': f's{station_no:02d}',
                             'platform': platform, 'ordinal': ordinal, 'retry': retry,
                             'dir': cast_id, 'source_dir': str(source), 'key_t': last_key,
                             'before': before, 'after': after, 'pose_before': state.get('pose'),
                             'quality': recording_quality(meta, sweep['min_saved_fps'])}
                    manifest['casts'].append(entry)
                    save()
                    print(json.dumps({'cast_id': cast_id, **entry['quality']}, ensure_ascii=False), flush=True)
                    if entry['quality']['accepted']:
                        break
        manifest['complete'] = True
    except BaseException as exc:
        manifest['error'] = str(exc)
        raise
    finally:
        save()
    return out


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stations', nargs='+', type=int, default=[19, 39, 50])
    parser.add_argument('--count', type=int, default=36)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--current', action='store_true', help='当前站位试录，不导航')
    parser.add_argument('--x', type=float, help='密集区固定世界x；只用于选站位，不用于样本投影')
    parser.add_argument('--interval-s', type=float, help='等待怪物补充的施法间隔；至少1.2秒，冻结到manifest')
    parser.add_argument('--hold-anchor', action='store_true', help='被推离所选站位后返回停稳；不按怪物边界走位')
    args = parser.parse_args()
    print(collect(args.stations, args.count, args.out, not args.current, args.x, args.interval_s, args.hold_anchor))
