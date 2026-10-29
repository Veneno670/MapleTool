"""主动实验的可达性、有限重试、独立施法确认和δ0早死样本回归。"""
import copy
import json

import pytest

from scripts import analyze_skill_sweep as analysis
from scripts import exp_skill_boundary_active as active
from scripts.skill_sweep_model import acceptance, fit_samples
from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from tests.test_skill_sweep import observation


def test_task_priority_maps_player_offset_to_opposite_skill_edge():
    for offset_edge, skill_edge in [('left', 'right'), ('right', 'left'),
                                   ('top', 'bottom'), ('bottom', 'top')]:
        assert active.task_skill_edge({'preset_label': offset_edge+'_out'}) == skill_edge
        assert active.task_skill_edge({'preset_label': offset_edge+'_bbox_-10'}) == offset_edge
    assert active.task_skill_edge({'preset_label': 'top_left'}) == 'bottom'


def test_priority_prefers_missing_edge_side_before_distance():
    pose = {'x': 0, 'feet_y': 0}
    tasks = [{'preset_label': 'top_bbox_-10_lateral_P2', 'target_pose': [0, 0, 2]},
             {'preset_label': 'top_bbox_+10_lateral_P2', 'target_pose': [500, 0, 2]},
             {'preset_label': 'top_bbox_+0_lateral_P2', 'target_pose': [10, 0, 2]}]
    priority = lambda t: active.task_priority(t, pose, {'top': counts}, 3)
    counts = {'hit': 2, 'miss': 4}
    assert min(tasks, key=priority) is tasks[1]  # 远处内侧先于近处外侧。
    counts = {'hit': 4, 'miss': 2}
    assert min(tasks, key=priority) is tasks[0]
    counts = {'hit': 2, 'miss': 2}
    assert min(tasks, key=priority) is tasks[0]  # 两侧都缺时先保留未命中机会。


def test_vertical_surface_probe_reaches_edge_on_lateral_slope_only():
    def platform(pid, y1, y2):
        return Platform(pid, [Foothold(pid, 0, 0, 0, y1, 600, y2, 0, 0)])
    graph = TopologyGraph('test', {1: platform(1, 200, 200),
        2: platform(2, -10, 230), 3: platform(3, 180, 420)}, [], [])
    graph.edges = [Edge(1, 1, 2, 'jump', 'right', (0, 600), (0, 600), 1)]
    mob = {'mob_id': 'a', 'track_id': 1, 'fresh': True, 'action': 'move',
           'world': [300, 200], 'world_bbox': [280, 150, 40, 50]}
    snapshot = {'pose': {'ok': True, 'platform': 1, 'x': 300, 'feet_y': 200},
                'self': {'position': 'visual', 'seen': True}, 'mobs': [mob]}
    positions = {'positions': [], 'bbox_edge_probes': {
        'box': [-170, 170, -70, 70], 'distances': [-10, 0, 10]}}
    cfg = {'platform_y_tolerance_px': 12, 'edge_margin': 20}
    tasks = active.generate_tasks(snapshot, positions, graph, cfg)
    selected = next(t for t in tasks if t['preset_label'] == 'bottom_bbox_-10_lateral_P2')
    assert selected['target_pose'] == [200, 70, 2]
    assert selected['probe_method'] == 'platform_surface_lateral'
    assert not any(t['preset_label'] == 'bottom_bbox_-10' for t in tasks)
    assert not any(t['target_pose'][2] == 3 for t in tasks)
    # 目标相对框top=80，越过bottom=70十像素，且整个水平框留≥20px余量。
    px, py, _ = selected['target_pose']
    assert mob['world_bbox'][1]-py == 80
    assert 280-px >= -150 and 320-px <= 150
    graph.edges.append(Edge(2, 1, 3, 'jump', 'right', (0, 600), (0, 600), 1))
    tasks = active.generate_tasks(snapshot, positions, graph, cfg)
    top = next(t for t in tasks if t['preset_label'] == 'top_bbox_-10_lateral_P3')
    assert top['target_pose'] == [250, 280, 3]


def test_candidates_reject_walls_edges_and_unreachable_platforms():
    def platform(pid, x1, x2, y):
        return Platform(pid, [Foothold(pid, 0, 0, x1, y, x2, y, 0, 0)])
    graph = TopologyGraph('test', {1: platform(1, 0, 600, 100), 2: platform(2, 0, 600, 160),
                                 3: platform(3, 0, 600, 200)}, [], [])
    graph.edges = [Edge(1, 1, 2, 'down_jump', 'none', (0, 600), (0, 600), 1)]
    snapshot = {'pose': {'ok': True, 'platform': 1, 'x': 100, 'feet_y': 100},
        'self': {'position': 'visual', 'seen': True}, 'mobs': [{'mob_id': 'a', 'track_id': 1, 'fresh': True,
        'action': 'move', 'world': [100, 100]}]}
    positions = {'positions': [{'label': str(i), 'offset': p, 'expected': 'diagnostic'}
                              for i, p in enumerate([[0, 0], [0, 60], [0, 100], [-100, 0], [0, 30]])]}
    tasks = active.generate_tasks(snapshot, positions, graph, {'platform_y_tolerance_px': 12, 'edge_margin': 20})
    assert {t['preset_label'] for t in tasks} == {'0', '1'}
    snapshot['stale'] = True
    assert active.generate_tasks(snapshot, positions, graph, {'platform_y_tolerance_px': 12, 'edge_margin': 20}) == []


def test_navigation_has_bounded_retry_and_preserves_attempts(monkeypatch):
    results = iter([{'ok': False}, {'ok': True}])
    monkeypatch.setattr(active, 'ready', lambda: {})
    monkeypatch.setattr(active, 'navigate_once', lambda *args: next(results))
    attempts, saved = [], []
    assert active.navigate_task({'target_pose': [1, 2, 3]}, {'nav_retries': 1}, attempts, lambda: saved.append(True))
    assert len(attempts) == len(saved) == 2
    monkeypatch.setattr(active, 'navigate_once', lambda *args: {'ok': False})
    assert not active.navigate_task({}, {'nav_retries': 1}, [], lambda: None)


def test_reacquisition_requires_unique_nearby_live_mob():
    task = {'mob_id': 'a', 'mob_track_id': 1, 'mob_world': [100, 200]}
    mob = {'mob_id': 'a', 'track_id': 2, 'world': [110, 200], 'fresh': True, 'action': 'move'}
    assert active.reacquire(task, {'mobs': [mob]}, 50) == mob
    assert active.reacquire(task, {'mobs': [mob, {**mob, 'track_id': 3}]}, 50) is None
    assert active.reacquire(task, {'mobs': [{**mob, 'action': 'die1'}]}, 50) is None
    assert active.reacquire(task, {'mobs': [mob], 'stale': True}, 50) is None


def test_destination_can_select_new_target_without_claiming_same_identity():
    task = {'mob_id': 'a', 'mob_track_id': 1, 'mob_world': [100, 200], 'relative_offset': [-170, 0]}
    mob = {'mob_id': 'b', 'track_id': 2, 'world': [1170, 200], 'fresh': True, 'action': 'move'}
    snapshot = {'pose': {'ok': True, 'x': 1000, 'feet_y': 200}, 'self': {'position': 'visual', 'seen': True}, 'mobs': [mob]}
    assert active.select_destination_target(task, snapshot, 50) == (mob, 'new_target_at_destination')
    mob['world'][0] = 1300
    assert active.select_destination_target(task, snapshot, 50) == (None, None)
    snapshot['self']['feet_screen'] = [500, 400]
    mob['bbox'] = [750, 370, 40, 40]
    assert active.select_destination_target(task, snapshot, 50, [700, 400]) == (mob, 'visible_roi_after_target_moved')
    mob['bbox'][0] = 900
    assert active.select_destination_target(task, snapshot, 50, [700, 400]) == (None, None)


def test_active_stations_count_selected_destination_not_collision_drift():
    physical = []
    task = {'target_pose': [300, 200, 1]}
    def entry(x):
        return {'task': task, 'pose_before': {'ok': True, 'platform': 1, 'x': x, 'feet_y': 200}}
    assert analysis.selected_station(entry(310), 'a', {}, physical, 64)[0] == 'physical-00'
    assert analysis.selected_station(entry(370), 'b', {}, physical, 64)[0] is None
    assert len(physical) == 1


@pytest.mark.parametrize('drop,confirmed', [(1, False), (37, False), (38, True), (40, True), (42, True), (43, False)])
def test_mp_consumption_requires_one_cast_cost(tmp_path, monkeypatch, drop, confirmed):
    before, after = tmp_path/'before.png', tmp_path/'after.png'
    values = {before: [1000, 2000], after: [1000-drop, 2000]}
    monkeypatch.setattr(analysis, 'read_mp_value', lambda path: values[path])
    assert analysis.confirm_cast_mp(before, after) is confirmed
    (tmp_path/'before_meta.json').write_text(json.dumps({'timestamp': 10}), encoding='utf-8')
    (tmp_path/'after_meta.json').write_text(json.dumps({'timestamp': 20}), encoding='utf-8')
    assert analysis.confirm_cast_mp(before, after) is None


def test_mp_confirms_all_miss_cast_and_takes_priority(monkeypatch, tmp_path):
    cfg = load_config()['skill_sweep']
    frames = [observation(i/25, [([600, 160, 40, 40], 'move')]) for i in range(-8, 26)]
    calls = []
    monkeypatch.setattr(analysis, 'confirm_cast_mp', lambda *args, **kwargs: calls.append(args) or True)
    rows, audit = analysis.annotate_cast('c1', 's1', frames, 0, cfg, 6, tmp_path)
    assert calls[0] == (tmp_path/'before.png', tmp_path/'after.png')
    assert audit['confirmed_cast'] and audit['confirmation_source'] == 'mp'
    assert audit['mp_confirmation'] == 'confirmed' and rows[0]['hit'] is False
    assert rows[0]['reasons'] == []
    frames[-1]['detections'][0]['action'] = 'hit1'
    _, audit = analysis.annotate_cast('c1', 's1', frames, 0, cfg, 6, tmp_path)
    assert audit['confirmation_source'] == 'mp'


def test_delta_zero_retains_early_death_without_later_positions():
    cfg = load_config()['skill_sweep']
    frames = [observation(i/25, [([390, 160, 40, 40], 'die1' if i == 2 else 'move')] if i <= 2 else [])
              for i in range(-8, 26)]
    rows, audit = analysis.annotate_cast('c1', 's1', frames, 0, cfg, 6)
    assert rows[0]['hit'] is True and rows[0]['reasons'] == []
    assert rows[0]['positions'] == {'0': [40, -40, 40, 40]}
    legacy = copy.deepcopy(cfg)
    legacy['delta_ms'] = [0, 100, 200, 300, 400, 500]
    old, _ = analysis.annotate_cast('c1', 's1', frames, 0, legacy, 6)
    assert 'delta_position_missing' in old[0]['reasons']
    metrics, _ = fit_samples(rows, [audit], cfg)
    assert metrics['valid_samples'] == 1 and len(metrics['delta_curve']) == 1
    assert acceptance(metrics, cfg)['gates']['delta_curve']


def test_completion_requires_edges_casts_and_regions():
    cfg = load_config()
    metrics = {'valid_samples': 320, 'valid_casts': 100, 'stations': 3,
        'edge_coverage': {e: {'hit': 3, 'miss': 3} for e in ('left', 'right', 'top', 'bottom')}}
    assert active.enough(metrics, 320, cfg)
    metrics['edge_coverage']['top']['miss'] = 2
    assert not active.enough(metrics, 320, cfg)


def test_mp_glyph_reference_reads_real_sized_hud(tmp_path):
    import cv2
    import numpy as np
    reference = json.loads((active.ROOT/'config/a7_mp_glyphs.json').read_text(encoding='utf-8'))
    def hud(name, current):
        image = np.zeros((768, 1366, 3), np.uint8)
        x, y, _, h = reference['crop']
        for start, number in ((reference['current_start'], current), (reference['maximum_start'], '6152')):
            for i, char in enumerate(number):
                at = x+start+i*reference['digit_step']
                glyph = np.array(reference['glyphs'][char], dtype=bool)
                image[y:y+h, at:at+reference['digit_width']][glyph] = 255
        path = tmp_path/name
        cv2.imencode('.png', image)[1].tofile(str(path))
        return path
    before, after = hud('before.png', '6152'), hud('after.png', '6112')
    assert analysis.read_mp_value(before) == [6152, 6152]
    assert analysis.confirm_cast_mp(before, after) is True


def test_resume_cannot_change_frozen_acquisition(tmp_path):
    cfg = load_config()
    positions = json.loads((active.ROOT/'config/a7_boundary_positions.json').read_text(encoding='utf-8'))
    out = tmp_path/'dataset'; out.mkdir()
    (out/'manifest.json').write_text(json.dumps({'method': 'active_boundary_patrol',
        'config': cfg, 'positions': positions, 'complete': False}), encoding='utf-8')
    with pytest.raises(ValueError, match='冻结参数'):
        active.collect(out, active.ROOT/'config/a7_boundary_positions.json', target_samples=999, resume=True)


def test_only_explicit_impossible_rope_space_excludes_a_route():
    attempts = [{'result': {'steps': [{'edge': 340, 'ok': False, 'reason': '绳两侧都没有助跑空间'},
                                      {'edge': 10, 'ok': False, 'reason': '定位丢失'},
                                      {'edge': 11, 'ok': True, 'reason': ''}]}}]
    assert active.impossible_edges(attempts) == {340}


def test_navigation_deadline_sends_stop_and_drains_server_request(monkeypatch):
    import threading
    stopped = threading.Event()
    paths = []
    def request(method, path, body=None, **kwargs):
        paths.append(path)
        if path == '/navigate':
            assert stopped.wait(1), '导航超时后没有急停'
            return {'ok': False, 'reason': '急停'}
        if path == '/stop':
            stopped.set()
            return {'ok': True}
        pytest.fail('超时请求未结束前不能继续其它操作')
    monkeypatch.setattr(active, 'request', request)
    result = active.navigate_once({'target_pose': [10, 20, 1]}, {'max_nav_time': .02, 'poll_s': .005})
    assert result['reason'] == 'nav_timeout' and not result['ok']
    assert paths == ['/navigate', '/stop']


def test_hud_sequence_confirms_instant_cost_hidden_by_later_regeneration(tmp_path, monkeypatch):
    cfg = load_config()['skill_sweep']
    roi = json.loads((active.ROOT/'config/a7_mp_glyphs.json').read_text(encoding='utf-8'))['crop']
    frames = [{'file': name, 't': t} for name, t in [('pre.png', -.05), ('cost.png', .2), ('regen.png', .8)]]
    (tmp_path/'hud.json').write_text(json.dumps({'roi': roi, 'frames': frames}), encoding='utf-8')
    values = {'pre.png': [6152, 6152], 'cost.png': [6112, 6152], 'regen.png': [6118, 6152]}
    monkeypatch.setattr(analysis, 'read_mp_value', lambda p: values[p.name])
    evidence = analysis.confirm_cast_hud(tmp_path, 0, cfg, 40)
    assert evidence['drop'] == 40 and evidence['after']['file'] == 'cost.png'
    values['cost.png'][0] = 6132
    assert analysis.confirm_cast_hud(tmp_path, 0, cfg, 40) is None
    values['cost.png'] = [6112, 7000]
    assert analysis.confirm_cast_hud(tmp_path, 0, cfg, 40) is None
