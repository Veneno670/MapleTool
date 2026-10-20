"""A7第四轮有限主动巡逻：扫描→可达候选→导航→录像→每50次离线分析。

仅调用现有白名单桥接；不修改motion/topology，不用预期标签填写样本。
"""
from __future__ import annotations

import argparse
import copy
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from scripts.collect_frames import coherent_frame
from scripts.exp_skill_sweep import ready, request, recording_quality, roi_at
from src.common.config import load_config
from types import SimpleNamespace
from src.player.tracker import SelfTracker
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.topology.planner import find_path


def write_json(path, value):
    path = Path(path)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def reachable(graph, pose):
    if not pose.get('ok') or pose.get('platform') not in graph.platforms:
        raise RuntimeError('有效平台定位缺失，停止实验')
    result, pending = {pose['platform']}, [pose['platform']]
    while pending:
        for edge in graph.out_edges(pending.pop()):
            if edge.target not in result:
                result.add(edge.target)
                pending.append(edge.target)
    return result


def vertical_surface_presets(mob, probes, graph, accessible, cfg):
    """在平台线段上反解垂直框探针，允许横向移动且保留水平框内余量。"""
    bx, by, bw, bh = mob['world_bbox']
    mx, my = mob['world']
    left, right, top, bottom = probes['box']
    margin = cfg['edge_margin']
    # 整个怪物框需处于左右边内，避免以水平越界制造垂直负例。
    core_lo, core_hi = bx+bw-right+margin, bx-left-margin
    if core_lo > core_hi:
        return []
    presets = []
    for edge, boundary in (('top', top), ('bottom', bottom)):
        for d in probes['distances']:
            desired_y = by+bh-boundary-d if edge == 'top' else by-boundary+d
            for pid in sorted(accessible):
                platform = graph.platforms[pid]
                candidates = []
                for segment in platform.segments:
                    if not segment.is_floor:
                        continue
                    lo = max(segment.x1, platform.x_min+margin, core_lo)
                    hi = min(segment.x2, platform.x_max-margin, core_hi)
                    if lo > hi:
                        continue
                    dy = segment.y2-segment.y1
                    x = segment.x1+(desired_y-segment.y1)*(segment.x2-segment.x1)/dy if dy else mx
                    x = min(hi, max(lo, x))
                    sy = platform.surface_y_at(x)
                    if sy is not None and abs(sy-desired_y) <= cfg['platform_y_tolerance_px']:
                        candidates.append((abs(sy-desired_y), abs(x-mx), x))
                if not candidates:
                    continue
                x = min(candidates)[2]
                if math.isclose(x, mx, abs_tol=1e-6):
                    continue  # 原来的同x框探针已经覆盖此点。
                presets.append({'label': f'{edge}_bbox_{d:+g}_lateral_P{pid}',
                    'offset': [x-mx, desired_y-my], 'expected': 'diagnostic',
                    'probe_box': probes['box'], 'probe_method': 'platform_surface_lateral'})
    return presets


def generate_tasks(snapshot, positions, graph, cfg):
    if snapshot.get('stale') or snapshot.get('self', {}).get('position') not in ('visual', 'estimated'):
        return []
    pose = snapshot['pose']
    accessible = reachable(graph, pose)
    tasks = []
    for mob in snapshot.get('mobs', []):
        world = mob.get('world')
        if not mob.get('fresh') or mob.get('action', '').startswith('die') or not world:
            continue
        mx, my = world
        presets = list(positions['positions'])
        probes, bbox = positions.get('bbox_edge_probes'), mob.get('world_bbox')
        if probes and bbox:
            x, y, w, h = bbox
            l, r, t, b = probes['box']
            # d>0代表框已进入技能边内，角色目标反解自同帧世界框。
            for d in probes['distances']:
                for edge, point in (
                    ('left', (x+w-l-d, my)), ('right', (x-r+d, my)),
                    ('top', (mx, y+h-t-d)), ('bottom', (mx, y-b+d))):
                    presets.append({'label': f'{edge}_bbox_{d:+g}',
                                    'offset': [point[0]-mx, point[1]-my], 'expected': 'diagnostic',
                                    'probe_box': probes['box']})
            presets.extend(vertical_surface_presets(mob, probes, graph, accessible, cfg))
        for preset in presets:
            dx, dy = preset['offset']
            x, y = mx+dx, my+dy
            platform = graph.locate(x, y, cfg['platform_y_tolerance_px'])
            if platform is None or platform.id not in accessible:
                continue
            if not platform.x_min+cfg['edge_margin'] <= x <= platform.x_max-cfg['edge_margin']:
                continue
            tasks.append({'mob_id': mob['mob_id'], 'mob_track_id': mob['track_id'],
                'mob_world': world, 'target_pose': [x, platform.surface_y_at(x), platform.id],
                'relative_offset': [dx, dy], 'preset_label': preset['label'],
                'probe_box': preset.get('probe_box'),
                'probe_method': preset.get('probe_method'),
                'expected_diagnostic': preset['expected']})
    tasks.sort(key=lambda t: abs(t['target_pose'][0]-pose['x'])+abs(t['target_pose'][1]-pose['feet_y']))
    return tasks


def navigate_once(task, cfg):
    """HTTP超时不等于导航停止；显式急停并消费原请求后才允许下一操作。"""
    x, y, platform = task['target_pose']
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request, 'POST', '/navigate', {'platform': platform, 'x': x}, timeout=120)
        deadline = time.perf_counter()+cfg['max_nav_time']
        while True:
            try:
                result = future.result(timeout=cfg['poll_s'])
                break
            except TimeoutError:
                # 宿主自身持续检测失焦并释放键；/status会遍历全部存储，不用于50ms轮询。
                if time.perf_counter() >= deadline:
                    request('POST', '/stop', {})
                    result = future.result(timeout=10)
                    return {'ok': False, 'reason': 'nav_timeout', 'server_result': result}
    pose = request('GET', '/pose')
    if any(word in result.get('reason', '') for word in ('失焦', '允许控制', '急停')):
        raise RuntimeError('导航被宿主中止: '+result['reason'])
    result['actual_pose'] = pose
    result['target_error_px'] = math.dist((pose['x'], pose['feet_y']), (x, y)) if pose.get('ok') else None
    result['ok'] = result.get('ok') is True and pose.get('ok') and pose.get('platform') == platform and result['target_error_px'] <= cfg['nav_tolerance_px']
    return result


def task_skill_edge(task):
    """原预设是角色相对怪物的偏移；框探针标签直接命名技能边。"""
    label = task['preset_label']
    edge = label.split('_')[0]
    if '_bbox_' in label:
        return edge
    return {'left': 'right', 'right': 'left', 'top': 'bottom', 'bottom': 'top'}.get(edge, edge)


def task_priority(task, pose, coverage, minimum):
    """补足边界两侧几何；预设内外只排序，不用于填写实际受击标签。"""
    counts = coverage.get(task_skill_edge(task), {})
    hit_need = max(0, minimum-counts.get('hit', 0))
    miss_need = max(0, minimum-counts.get('miss', 0))
    label = task['preset_label']
    if '_bbox_' in label:
        depth = float(label.split('_bbox_', 1)[1].split('_', 1)[0])
    else:
        depth = 1 if label.endswith('_in') else (-1 if label.endswith('_out') else 0)
    # 数量相等时先保留外侧机会；缺命中更多时优先内侧，避免外侧永远占队列。
    desired_sign = 1 if hit_need > miss_need else -1
    side_rank = 0 if depth*desired_sign > 0 else (1 if depth == 0 else 2)
    distance = abs(task['target_pose'][0]-pose['x'])+abs(task['target_pose'][1]-pose['feet_y'])
    return -(hit_need+miss_need), side_rank, distance


def navigate_task(task, cfg, attempts, save):
    for retry in range(cfg['nav_retries']+1):
        result = navigate_once(task, cfg)
        attempts.append({'task': task, 'retry': retry, 'result': result, 'timestamp': time.time()})
        save()
        print(json.dumps({'navigation': task.get('preset_label'), 'retry': retry,
                          'ok': result.get('ok'), 'reason': result.get('reason'),
                          'target_error_px': result.get('target_error_px')}, ensure_ascii=False), flush=True)
        if result.get('ok'):
            return True
    return False


def reacquire(task, snapshot, tolerance):
    if snapshot.get('stale'):
        return None
    matches = [m for m in snapshot.get('mobs', []) if m['mob_id'] == task['mob_id']
               and m.get('fresh') and not m['action'].startswith('die') and m.get('world')
               and math.dist(m['world'], task['mob_world']) <= tolerance]
    exact = next((m for m in matches if m['track_id'] == task['mob_track_id']), None)
    # 旧ID未保留时，只接受唯一空间候选；不跨群怪猜身份。
    return exact if exact is not None else (matches[0] if len(matches) == 1 else None)


def select_destination_target(task, snapshot, tolerance, roi_size=None):
    """原目标移走后，按实际相对位置重新选活怪；这不是声称旧ID延续。"""
    mob = reacquire(task, snapshot, tolerance)
    if mob is not None:
        return mob, 'reacquired_original'
    pose = snapshot.get('pose') or {}
    if (snapshot.get('stale') or not pose.get('ok')
            or snapshot.get('self', {}).get('position') not in ('visual', 'estimated')):
        return None, None
    dx, dy = task['relative_offset']
    expected = pose['x']-dx, pose['feet_y']-dy
    choices = [(math.dist(m['world'], expected), m['track_id'], m)
               for m in snapshot.get('mobs', []) if m.get('fresh') and m.get('world')
               and not m['action'].startswith('die')]
    choices = [c for c in choices if c[0] <= tolerance]
    if choices:
        return min(choices)[2], 'new_target_at_destination'
    if roi_size is not None:
        # 预设目标已移动也保留ROI里其它实际活怪；记录偏离意图，不筛自动标签。
        feet = snapshot['self'].get('feet_screen')
        if feet:
            fw, fh = roi_size
            visible = []
            for mob in snapshot.get('mobs', []):
                bbox = mob.get('bbox')
                if not mob.get('fresh') or not mob.get('world') or mob['action'].startswith('die') or not bbox:
                    continue
                x, y, w, h = bbox
                if x < feet[0]+fw/2 and x+w > feet[0]-fw/2 and y < feet[1]+fh/2 and y+h > feet[1]-fh/2:
                    visible.append((math.dist(mob['world'], (pose['x'], pose['feet_y'])), mob['track_id'], mob))
            if visible:
                return min(visible)[2], 'visible_roi_after_target_moved'
    return None, None


def impossible_edges(attempts):
    # 这是宿主明确给出的几何不可执行证据；短暂落空/超时不能据此删路。
    return {step['edge'] for attempt in attempts for step in attempt['result'].get('steps', [])
            if not step.get('ok') and step.get('reason') == '绳两侧都没有助跑空间'}


def route_viable(graph, pose, target, blocked, speed):
    plan = find_path(graph, pose['platform'], pose['x'], target[2], speed, target[0])
    return plan is not None and not any(s.edge.id in blocked for s in plan.steps)


def experiment_with_hud(body, destination, cfg, failed):
    """只读小HUD序列；不额外按键，不跑并行怪物检测。"""
    reference = json.loads((ROOT/'config/a7_mp_glyphs.json').read_text(encoding='utf-8'))
    roi = ','.join(map(str, reference['crop']))
    info = json.loads((ROOT/'.runtime/bridge.json').read_text(encoding='utf-8'))
    destination.mkdir(parents=True, exist_ok=False)
    (destination/'hud').mkdir()
    stopped = threading.Event()
    rows, errors = [], []
    def record():
        last = None
        while not stopped.is_set():
            try:
                query = Request(info['url']+'/frame?metadata=1&roi='+roi, headers={'X-Token': info['token']})
                with urlopen(query, timeout=2) as response:
                    meta = json.loads(response.headers['X-Observation'])
                    png = response.read()
                identity = meta['frame_id'], meta['timestamp']
                if identity != last:
                    last = identity
                    name = f'hud/{len(rows):04d}.png'
                    (destination/name).write_bytes(png)
                    rows.append({'file': name, 't': meta['timestamp'], 'frame_id': meta['frame_id']})
            except Exception as exc:
                errors.append(str(exc))
                break
            stopped.wait(cfg['poll_s'])
    thread = threading.Thread(target=record, name='A7HudRecorder', daemon=True)
    thread.start()
    try:
        return request('POST', '/experiment', body, timeout=30, error_destination=failed)
    finally:
        stopped.set()
        thread.join(timeout=3)
        write_json(destination/'hud.json', {'roi': reference['crop'], 'frames': rows, 'errors': errors})


def wait_still(player, cfg):
    deadline, first = time.perf_counter()+cfg['still_max_s'], None
    trace = []
    wait_still.last_trace = trace
    while time.perf_counter() < deadline:
        png, meta = coherent_frame()
        image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        found = player.locate_once(image)
        view = SimpleNamespace(feet_screen=found[0] if found else None, position='visual' if found else 'unusable',
                               reason='located' if found else 'not_located')
        usable = view.feet_screen is not None
        trace.append({'t': meta['timestamp'], 'usable': usable, 'feet': view.feet_screen,
                      'reason': view.reason, 'remaining_s': deadline-time.perf_counter()})
        if usable:
            if first and meta['timestamp']-first[0] >= cfg['still_window_s']:
                if math.dist(view.feet_screen, first[1]) < cfg['still_threshold_px']:
                    return png, meta, image, view
                first = None
            if first is None:
                first = meta['timestamp'], view.feet_screen
        else:
            first = None
        time.sleep(cfg['poll_s'])
    return None


def run_analysis(out, quick=True):
    cmd = [sys.executable, str(ROOT/'scripts/analyze_skill_sweep.py'), '--dataset', str(out), '--out', str(out/'analysis')]
    cmd += ['--quick'] if quick else ['--finalize', '--verify']
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
    (out/'analysis.log').write_text(result.stdout+result.stderr, encoding='utf-8')
    if result.returncode:
        raise RuntimeError(f'分析失败，查看 {out}/analysis.log')
    return json.loads((out/'analysis/summary.json').read_text(encoding='utf-8'))


def enough(metrics, target, cfg):
    return metrics['valid_samples'] >= target and metrics['valid_casts'] >= 100 and metrics['stations'] >= 3 and all(
        metrics['edge_coverage'][e][k] >= cfg['skill_sweep']['min_edge_each']
        for e in ('left', 'right', 'top', 'bottom') for k in ('hit', 'miss'))


def collect(out, positions_path, target_samples=None, interval_s=None, max_nav_time=None, max_casts=None, resume=False, still_max_s=None):
    out = Path(out).resolve()
    existing = json.loads((out/'manifest.json').read_text(encoding='utf-8')) if resume else None
    cfg = load_config()
    if existing:
        if existing.get('method') != 'active_boundary_patrol' or existing.get('complete'):
            raise ValueError('只能续录未完成的主动采集目录')
        cfg = copy.deepcopy(existing['config'])
    active, sweep = cfg['skill_boundary_active'], cfg['skill_sweep']
    active.setdefault('scan_every_casts', load_config()['skill_boundary_active']['scan_every_casts'])
    for key, value in (('target_samples', target_samples), ('interval_s', interval_s), ('max_nav_time', max_nav_time), ('max_casts', max_casts), ('still_max_s', still_max_s)):
        if value is not None:
            if existing and active[key] != value and key != 'still_max_s':
                raise ValueError('续录不能改变冻结参数: '+key)
            active[key] = value
    if min(active['target_samples'], active['max_nav_time'], active['max_casts'], active['still_max_s']) <= 0 or active['interval_s'] < 0:
        raise ValueError('样本数/导航时限/施法上限须为正；间隔不能为负')
    if still_max_s is not None and still_max_s < cfg['skill_boundary_active']['still_window_s']:
        raise ValueError('站定等待预算必须覆盖观测窗口')
    positions = json.loads(Path(positions_path).read_text(encoding='utf-8'))
    if existing and existing['positions'] != positions:
        raise ValueError('续录不能改变冻结预设')
    if not positions.get('positions') or any(len(p['offset']) != 2 or not all(math.isfinite(v) for v in p['offset']) for p in positions['positions']):
        raise ValueError('预设位置无效')
    # 所有分析门限/采集参数在首键前冻结；默认配置与A5检测参数不被在线改动。
    active['edge_margin'] = cfg['motion']['edge_margin']
    graph = load_or_build(ROOT/'data/maps'/cfg['bot']['map_id'], Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    pcfg = cfg['perception']
    player = SelfTracker(ROOT/cfg['character']['template_dir'], pcfg['self_tracking'],
                         float(pcfg.get('screen_to_world', 1.)), pcfg.get('exclude', []))
    cv2.setNumThreads(cfg['perception']['opencv_threads'])
    out.mkdir(parents=True, exist_ok=resume)
    manifest = existing or {'schema_version': 2, 'method': 'active_boundary_patrol', 'created': datetime.now().isoformat(),
        'config': cfg, 'positions': positions, 'map_id': graph.map_id,
        'default_config_sha256': hashlib.sha256((ROOT/'config/default.yaml').read_bytes()).hexdigest(),
        'casts': [], 'navigation': [], 'failures': [], 'rounds': [], 'complete': False,
        'cap_policy': 'exclude_all_saturated_cast_negatives_before_fit'}
    save = lambda: write_json(out/'manifest.json', manifest)
    if existing:
        manifest.setdefault('interruptions', []).append({k: manifest.get(k) for k in ('error', 'stop_reason')})
        manifest.pop('error', None)
        manifest.pop('stop_reason', None)
    session = len(manifest.get('acquisition_sessions', []))
    source = out/f'collector-session-{session:02d}.py'
    shutil.copyfile(Path(__file__), source)
    manifest.setdefault('acquisition_sessions', []).append({'started': datetime.now().isoformat(),
        'start_cast': len(manifest['casts']), 'source': source.name,
        'effective_acquisition': copy.deepcopy(active),
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest()})
    save()
    cooldown, metrics = {}, None
    visits = {int(k): v for k, v in manifest.get('platform_visits', {}).items()}
    last_scan_cast = manifest.get('last_scan_cast', 0)
    blocked = impossible_edges(manifest['navigation'])
    manifest['impossible_route_edges'] = sorted(blocked)
    speed = Physics.from_cfg(cfg['physics']).walk_speed
    last_key, nav_failures, empty_rounds, previous = None, 0, 0, 0
    if manifest['casts']:
        last_meta = json.loads((out/manifest['casts'][-1]['dir']/'meta.json').read_text(encoding='utf-8'))
        last_key = next(e['t'] for e in last_meta['key_events'] if e['key'] == 'attack' and e['down'])
    if (out/'analysis/summary.json').exists():
        metrics = json.loads((out/'analysis/summary.json').read_text(encoding='utf-8'))
        previous = metrics['valid_samples']
    try:
        for round_no in range(len(manifest['rounds']), active['max_rounds']):
            batch_start = len(manifest['casts'])
            for _ in range(active['batch_casts']):
                if (out/'STOP').exists():
                    raise RuntimeError('检测到STOP文件，停止实验并保留证据')
                state = ready()
                pose = state['pose']
                snapshot = request('GET', '/perception')
                probe_positions = copy.deepcopy(positions)
                if metrics and metrics.get('box') and probe_positions.get('bbox_edge_probes'):
                    # 根据训练拟合边补采；不按测试一致率选位置或改标签。
                    probe_positions['bbox_edge_probes']['box'] = metrics['box']
                tasks = generate_tasks(snapshot, probe_positions, graph, active)
                tasks = [t for t in tasks if route_viable(graph, pose, t['target_pose'], blocked, speed)]
                now = time.perf_counter()
                tasks = [t for t in tasks if now-cooldown.get((t['mob_track_id'], t['preset_label']), -math.inf) >= active['task_cooldown_s']]
                if metrics:
                    # 欠覆盖边优先；已达标的边仍可贡献样本，不能因预期命中筛标签。
                    tasks.sort(key=lambda t: task_priority(t, pose, metrics['edge_coverage'], sweep['min_edge_each']))
                else:
                    tasks.sort(key=lambda t: not ('_out' in t['preset_label'] or '_bbox_-10' in t['preset_label']))
                if len(manifest['casts'])-last_scan_cast >= active['scan_every_casts']:
                    tasks = []
                    last_scan_cast = len(manifest['casts'])
                    manifest['last_scan_cast'] = last_scan_cast
                if not tasks:
                    # /perception只看当前视口；有限访问其它可达平台以扫描全图。
                    accessible = reachable(graph, pose)
                    choices = []
                    for pid in accessible:
                        p = graph.platforms[pid]
                        if pid == pose['platform'] or p.x_max-p.x_min < 2*active['edge_margin']:
                            continue
                        x = (p.x_min+p.x_max)/2
                        plan = find_path(graph, pose['platform'], pose['x'], pid, Physics.from_cfg(cfg['physics']).walk_speed, x)
                        if plan and not any(s.edge.id in blocked for s in plan.steps):
                            choices.append((visits.get(pid, 0), plan.total_time, pid, x))
                    if not choices:
                        break
                    _, _, pid, x = min(choices)
                    task = {'target_pose': [x, graph.platforms[pid].surface_y_at(x), pid], 'preset_label': 'patrol_scan'}
                else:
                    task = tasks[0]
                    cooldown[task['mob_track_id'], task['preset_label']] = now
                success = navigate_task(task, active, manifest['navigation'], save)
                nav_failures = 0 if success else nav_failures+1
                if not success:
                    blocked.update(impossible_edges(manifest['navigation']))
                    manifest['impossible_route_edges'] = sorted(blocked)
                    manifest['failures'].append({'task': task, 'reason': 'nav_failed'})
                    save()
                    if nav_failures >= active['consecutive_nav_failures']:
                        raise RuntimeError('连续五个目标导航失败，停止实验')
                    continue
                if task['preset_label'] == 'patrol_scan':
                    visits[task['target_pose'][2]] = visits.get(task['target_pose'][2], 0)+1
                    manifest['platform_visits'] = visits
                    save()
                    continue
                visits[task['target_pose'][2]] = visits.get(task['target_pose'][2], 0)+1
                manifest['platform_visits'] = visits
                refreshed = request('GET', '/perception')
                mob, target_policy = select_destination_target(task, refreshed, active['mob_move_tolerance_px'], sweep['roi_size'])
                if mob is None:
                    manifest['failures'].append({'task': task, 'reason': 'target_moved_or_missing'})
                    save()
                    continue
                task['reacquired_track_id'] = mob['track_id']
                task['reacquired_world'] = mob['world']
                task['destination_target_policy'] = target_policy
                task['destination_offset_error_px'] = math.dist(
                    (refreshed['pose']['x']-mob['world'][0], refreshed['pose']['feet_y']-mob['world'][1]), task['relative_offset'])
                if last_key is not None:
                    time.sleep(max(0, sweep['interval_s']-(time.perf_counter()-last_key)))
                still = wait_still(player, active)
                if still is None:
                    manifest['failures'].append({'task': task, 'reason': 'not_still', 'observations': wait_still.last_trace})
                    save()
                    continue
                png, before, image, view = still
                state = {'pose': before['pose']}
                cast_id = f'c{len(manifest["casts"]):05d}'
                roi = roi_at(view.feet, sweep['roi_size'], (image.shape[1], image.shape[0]))
                destination = out/cast_id
                result = experiment_with_hud({'steps': [{'tap': 'attack', 'ms': sweep['attack_ms']}],
                    'pre_ms': sweep['pre_ms'], 'post_ms': sweep['post_ms'], 'fps': sweep['fps'], 'roi': roi,
                    'label': 'a7-active-'+cast_id}, destination, active, out/'failed-recordings')
                shutil.copytree(Path(result['dir']), destination, dirs_exist_ok=True)
                (destination/'before.png').write_bytes(png)
                write_json(destination/'before_meta.json', before)
                after_png, after = coherent_frame()
                (destination/'after.png').write_bytes(after_png)
                write_json(destination/'after_meta.json', after)
                meta = json.loads((destination/'meta.json').read_text(encoding='utf-8'))
                keys = [e['t'] for e in meta['key_events'] if e['key'] == 'attack' and e['down']]
                quality = recording_quality(meta, sweep['min_saved_fps'])
                manifest['casts'].append({'cast_id': cast_id, 'station_id': cast_id, 'platform': state['pose']['platform'],
                    'dir': cast_id, 'task': task, 'timestamp': time.time(), 'pose_before': state['pose'],
                    'before': before, 'after': after, 'quality': quality})
                save()
                if len(keys) != 1:
                    raise RuntimeError('录像不是恰好一次攻击down')
                last_key = keys[0]
                print(json.dumps({'cast_id': cast_id, 'preset': task['preset_label'], 'platform': state['pose']['platform'], **quality}, ensure_ascii=False), flush=True)
                time.sleep(active['interval_s'])
                if len(manifest['casts']) >= active['max_casts']:
                    break
            metrics = run_analysis(out)
            empty_rounds = empty_rounds+1 if metrics['valid_samples'] == previous else 0
            previous = metrics['valid_samples']
            progress = {'round': round_no, 'casts': len(manifest['casts']), 'new_casts': len(manifest['casts'])-batch_start,
                'valid_samples': previous, 'valid_casts': metrics['valid_casts'], 'stations': metrics['stations'],
                'edge_coverage': metrics['edge_coverage'], 'empty_rounds': empty_rounds}
            progress['probe_box'] = metrics['box']
            manifest['rounds'].append(progress)
            save()
            print(json.dumps(progress, ensure_ascii=False), flush=True)
            if enough(metrics, active['target_samples'], cfg):
                manifest['complete'], manifest['stop_reason'] = True, 'target_and_coverage_reached'
                break
            if empty_rounds >= active['empty_rounds'] or len(manifest['casts']) >= active['max_casts']:
                manifest['stop_reason'] = 'no_progress' if empty_rounds >= active['empty_rounds'] else 'max_casts'
                break
        else:
            manifest['stop_reason'] = 'max_rounds'
    except BaseException as exc:
        manifest['error'] = str(exc)
        manifest['stop_reason'] = 'interrupted_or_failed'
        raise
    finally:
        save()
    return out


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target-samples', type=int)
    parser.add_argument('--positions', type=Path, default=ROOT/'config/a7_boundary_positions.json')
    parser.add_argument('--interval-s', type=float)
    parser.add_argument('--max-nav-time', type=float)
    parser.add_argument('--max-casts', type=int)
    parser.add_argument('--resume', action='store_true', help='续录同一未完成目录，冻结配置/预设不变')
    parser.add_argument('--still-max-s', type=float, help='只增加采集等待预算；实际值保存在每段session，不改站定/分析位移门限')
    parser.add_argument('--output', type=Path, default=ROOT/'.runtime/datasets/m4/skill-sweep/a7-active-round4')
    args = parser.parse_args()
    collect(args.output, args.positions, args.target_samples, args.interval_s, args.max_nav_time, args.max_casts, args.resume, args.still_max_s)
