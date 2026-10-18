"""A7 实验的审计、数据泄漏和保守排除规则。"""
import importlib

import pytest


def module(name):
    # 缺少实现时给出明确失败，避免把导入错误当成已执行的用例。
    try:
        return importlib.import_module('scripts.' + name)
    except ModuleNotFoundError:
        pytest.fail('A7 implementation missing: ' + name)


def test_sweep_rejects_low_saved_fps_and_duplicate_timestamps():
    m = module('exp_skill_sweep')
    assert not m.recording_quality({'frames': [{'t': 0}, {'t': .1}]}, 20)['accepted']
    assert not m.recording_quality({'frames': [{'t': 0}, {'t': 0}]}, 20)['accepted']
    assert m.recording_quality({'frames': [{'t': 0}, {'t': .04}, {'t': .08}]}, 20)['accepted']


def test_split_keeps_entire_casts_together_and_is_reproducible():
    m = module('skill_sweep_model')
    rows = [{'cast_id': str(c)} for c in range(10) for _ in range(c + 1)]
    train, test = m.split_casts(rows, .7, 1007)
    assert len(train) == 7 and len(test) == 3 and not set(train) & set(test)
    assert m.split_casts(rows[::-1], .7, 1007) == (train, test)


def test_cap_negatives_are_censored_without_using_fitted_box():
    m = module('skill_sweep_model')
    rows = [{'hit': True, 'reasons': []} for _ in range(6)] + [
        {'hit': False, 'reasons': [], 'positions': {'0': [999, 999, 20, 20]}}]
    m.censor_cap(rows, 6)
    assert rows[-1]['reasons'] == ['mob_count_censored']
    assert all(not r['reasons'] for r in rows[:-1])


def test_overlap_uses_box_edges_not_centres_and_rejects_touching():
    m = module('skill_sweep_model')
    assert m.overlaps([169, 69, 20, 20], [-170, 170, -70, 70])
    assert not m.overlaps([170, 0, 20, 20], [-170, 170, -70, 70])


def test_fitter_learns_boundary_from_both_labels():
    m = module('skill_sweep_model')
    rows = []
    for x in range(130, 211, 2):
        rows.append({'bbox': [x, -20, 10, 20], 'hit': x < 184})
    fit = m.fit_box(rows, [-170, 170, -70, 70], 80, 2, 12)
    assert fit['box'][1] == 184
    assert fit['agreement'] == 1


def test_edge_coverage_ignores_far_off_axis_monsters():
    m = module('skill_sweep_model')
    rows = [{'bbox': [170, 900, 30, 30], 'hit': False},
            {'bbox': [170, 0, 30, 30], 'hit': False},
            {'bbox': [169, 0, 30, 30], 'hit': True}]
    coverage = m.edge_coverage(rows, [-170, 170, -70, 70], 20)
    assert coverage['right'] == {'hit': 1, 'miss': 1, 'inside': 1, 'outside': 1}


def test_manual_labels_are_required_and_duplicate_ids_rejected():
    m = module('skill_sweep_model')
    review = {'samples': [{'sample_id': str(i), 'auto_hit': i < 20, 'manual_hit': None}
                          for i in range(40)]}
    assert m.review_metrics(review, 40)['accuracy'] is None
    for row in review['samples']:
        row['manual_hit'] = row['auto_hit']
    assert m.review_metrics(review, 40)['accuracy'] == 1
    review['samples'][1]['sample_id'] = '0'
    with pytest.raises(ValueError):
        m.review_metrics(review, 40)


def test_missing_any_gate_prevents_calibration():
    m = module('skill_sweep_model')
    metrics = {'valid_samples': 300, 'valid_casts': 100, 'stations': 3,
               'test_agreement': .9, 'edge_coverage': {e: {'hit': 3, 'miss': 3}
               for e in ('left', 'right', 'top', 'bottom')},
               'manual': {'reviewed': 40, 'accuracy': .95},
               'delta_ms': 200, 'delta_curve': [1]*6, 'symmetry_difference_px': 2,
               'sampling_audited': True, 'regression_verified': False}
    assert not m.acceptance(metrics)['passed']
    metrics['regression_verified'] = True
    assert m.acceptance(metrics)['passed']
    metrics['edge_coverage']['top']['miss'] = 2
    assert not m.acceptance(metrics)['passed']


def observation(t, mobs, feet=(350, 200)):
    return {'t': t, 'file': f'{t:.2f}.png', 'self': {'position': 'unusable' if feet is None else 'visual', 'feet_screen': feet},
            'detections': [{'mob_id': '0130100', 'bbox': b, 'action': action, 'score': .9}
                           for b, action in mobs]}


def test_annotation_confirms_hit_transition_and_preserves_same_frame_offsets():
    m = module('analyze_skill_sweep')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    frames = [observation(i/25, [([390+i, 160, 40, 40], 'hit1' if i >= 15 else 'move')])
              for i in range(-8, 26)]
    samples, audit = m.annotate_cast('c1', 's1', frames, 0, cfg, 6)
    assert not audit['reasons']
    assert len(samples) == 1 and samples[0]['hit'] is True
    assert samples[0]['positions']['0'] == [39, -40, 40, 40]
    assert samples[0]['hit_evidence']['action'] == 'hit1'
    assert not samples[0]['reasons']


def test_annotation_does_not_call_disappearance_a_miss():
    m = module('analyze_skill_sweep')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    frames = [observation(i/25, [([390, 160, 40, 40], 'move')] if i < 10 else [])
              for i in range(-8, 26)]
    samples, _ = m.annotate_cast('c1', 's1', frames, 0, cfg, 6)
    assert samples[0]['hit'] is None
    assert 'post_missing' in samples[0]['reasons']


def test_moving_player_or_preexisting_hit_is_excluded():
    m = module('analyze_skill_sweep')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    frames = [observation(i/25, [([390, 160, 40, 40], 'hit1')], feet=(350+i, 200))
              for i in range(-8, 26)]
    samples, audit = m.annotate_cast('c1', 's1', frames, 0, cfg, 6)
    assert 'player_not_stationary' in audit['reasons']
    assert 'preexisting_hit' in samples[0]['reasons']


def test_delta_selection_cannot_read_test_labels():
    m = module('skill_sweep_model')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    samples = [{'cast_id': str(c), 'reasons': [], 'hit': x < 170,
                'positions': {str(d): [x, 0, 10, 10] for d in cfg['delta_ms']}}
               for c in range(10) for x in (160, 180)]
    for row in samples:
        row['station_id'] = str(int(row['cast_id'])%3)
    audit = [{'cast_id': str(c), 'station_id': str(c%3), 'reasons': [], 'quality': {}} for c in range(10)]
    first, _ = m.fit_samples(samples, audit, cfg)
    for row in samples:
        if row['cast_id'] in first['test_cast_ids']:
            row['hit'] = not row['hit']
    second, _ = m.fit_samples(samples, audit, cfg)
    assert first['box'] == second['box'] and first['delta_ms'] == second['delta_ms']
    assert first['test_agreement'] == 1 and second['test_agreement'] == 0


def test_empty_key_presses_do_not_satisfy_casts_or_stations():
    m = module('skill_sweep_model')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    audits = [{'cast_id': str(i), 'station_id': str(i%3), 'reasons': [],
               'hit_targets': 0, 'quality': {}} for i in range(120)]
    metrics, _ = m.fit_samples([], audits, cfg)
    assert metrics['valid_casts'] == 0 and metrics['stations'] == 0


def test_pre_hit_then_later_hit_cannot_certify_new_cast():
    m = module('analyze_skill_sweep')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    frames = [observation(i/25, [([390, 160, 40, 40], 'hit1')]) for i in range(-8, 26)]
    _, audit = m.annotate_cast('c1', 's1', frames, 0, cfg, 6)
    assert audit['confirmed_cast'] is False


def test_cast_requirement_counts_only_casts_contributing_eligible_samples():
    m = module('skill_sweep_model')
    cfg = module('exp_skill_sweep').load_config()['skill_sweep']
    samples = [{'cast_id': str(c), 'station_id': str(c%3), 'hit': True, 'reasons': [],
                'positions': {str(d): [0, 0, 10, 10] for d in cfg['delta_ms']}}
               for c in range(50) for _ in range(6)]
    audits = [{'cast_id': str(c), 'confirmed_cast': True, 'station_id': str(c%3),
               'reasons': [], 'quality': {}} for c in range(100)]
    metrics, _ = m.fit_samples(samples, audits, cfg)
    assert metrics['valid_casts'] == 50 and metrics['confirmed_casts'] == 100


def test_duplicate_recording_identity_does_not_depend_on_label():
    m = module('analyze_skill_sweep')
    meta = {'roi': [0, 0, 700, 400], 'key_events': [{'t': 1, 'key': 'attack', 'down': True}],
            'frames': [{'t': .9, 'frame_id': 10, 'file': 'a.png'}, {'t': 1.1, 'frame_id': 11, 'file': 'b.png'}]}
    assert m.recording_identity(meta) == m.recording_identity({**meta, 'label': 'copied'})


def test_station_provenance_merges_same_physical_stand():
    m = module('analyze_skill_sweep')
    stations = []
    first = m.physical_station({'pose_before': {'ok': True, 'platform': 50, 'x': 300, 'feet_y': 1300}}, stations, 64)
    second = m.physical_station({'pose_before': {'ok': True, 'platform': 50, 'x': 308, 'feet_y': 1300}}, stations, 64)
    third = m.physical_station({'pose_before': {'ok': True, 'platform': 50, 'x': 600, 'feet_y': 1300}}, stations, 64)
    assert first == second and third != first
    assert m.physical_station({'pose_before': {'ok': False}}, stations, 64) is None


def test_manual_review_cannot_swap_in_another_good_sample():
    m = module('analyze_skill_sweep')
    expected = [{'sample_id': 'a', 'evidence_sha256': 'hash-a'},
                {'sample_id': 'b', 'evidence_sha256': 'hash-b'}]
    review = {'samples': [{'sample_id': 'a', 'evidence_sha256': 'hash-a', 'manual_hit': True},
                           {'sample_id': 'b', 'evidence_sha256': 'hash-b', 'manual_hit': False}]}
    m.validate_review(review, expected)
    review['samples'][1]['sample_id'] = 'c'
    with pytest.raises(ValueError):
        m.validate_review(review, expected)


def test_config_cannot_lower_users_acceptance_floor():
    m = module('skill_sweep_model')
    metrics = {'valid_samples': 299, 'valid_casts': 99, 'stations': 2,
               'test_agreement': .89, 'edge_coverage': {e: {'hit': 2, 'miss': 2}
               for e in ('left', 'right', 'top', 'bottom')},
               'manual': {'reviewed': 39, 'accuracy': .94}, 'delta_ms': 0,
               'delta_curve': [1]*6, 'symmetry_difference_px': 0,
               'sampling_audited': True, 'regression_verified': True}
    gates = m.acceptance(metrics, {'min_samples': 1, 'min_casts': 1, 'min_stations': 1,
        'min_edge_each': 1, 'min_test_agreement': .1, 'review_count': 1, 'min_review_accuracy': .1})
    assert not gates['passed']
    assert all(not gates['gates'][k] for k in ('sample_count', 'casts_and_stations',
        'edge_coverage', 'test_agreement', 'manual_quality'))


def test_label_audit_can_review_hit_with_missing_later_geometry():
    m = module('analyze_skill_sweep')
    rows = [{'sample_id': 'early-death', 'hit': True, 'reasons': ['delta_position_missing'],
             'positions': {'0': [30, -10, 20, 20]}},
            {'sample_id': 'ambiguous', 'hit': True, 'reasons': ['identity_ambiguous'],
             'positions': {'0': [30, -10, 20, 20]}}]
    pool = m.label_review_candidates(rows, 500)
    assert [r['sample_id'] for r in pool] == ['early-death']
    assert pool[0]['bbox'] == [30, -10, 20, 20]


def test_acquisition_pause_does_not_change_frozen_analysis_rules():
    import copy
    m = module('analyze_skill_sweep')
    original = module('exp_skill_sweep').load_config()
    explicit = copy.deepcopy(original)
    original['skill_sweep'].pop('station_separation_px', None)
    explicit['skill_sweep']['interval_s'] = 8.0
    assert m.analysis_config(original) == m.analysis_config(explicit)
    changed = copy.deepcopy(explicit)
    changed['skill_sweep']['stationary_px'] = 4
    assert m.analysis_config(original) != m.analysis_config(changed)
    changed = copy.deepcopy(explicit)
    changed['skill_sweep']['station_separation_px'] = 80
    assert m.analysis_config(original) != m.analysis_config(changed)


def test_knockback_drift_cannot_count_as_additional_selected_stations():
    m = module('analyze_skill_sweep')
    anchors, physical = {}, []
    def entry(x):
        return {'pose_before': {'ok': True, 'platform': 50, 'x': x, 'feet_y': 1300}}
    first, displacement = m.selected_station(entry(300), 'batch/s0', anchors, physical, 64)
    nearby, displacement = m.selected_station(entry(308), 'batch/s0', anchors, physical, 64)
    drift, displacement = m.selected_station(entry(700), 'batch/s0', anchors, physical, 64)
    assert first == nearby and drift is None and displacement == 400
    assert len(physical) == 1
    assert m.selected_station({'pose_before': {'ok': False}}, 'batch/s1', anchors, physical, 64) == (None, None)


def test_failed_anchor_recovery_stops_before_any_experiment(tmp_path, monkeypatch):
    import json
    m = module('exp_skill_sweep')
    cfg = m.load_config()
    monkeypatch.setattr(m, 'load_config', lambda: cfg)
    monkeypatch.setattr(m.time, 'sleep', lambda _: None)
    def state(x):
        return {'pose': {'ok': True, 'platform': 47, 'x': x, 'feet_y': 1502}}
    states = iter([state(300), state(300), state(700), state(700), state(700), state(700)])
    monkeypatch.setattr(m, 'ready', lambda: next(states))
    calls = []
    monkeypatch.setattr(m, 'request', lambda method, path, body, **kwargs: calls.append((path, body)) or {'ok': True})
    out = tmp_path/'recovery'
    with pytest.raises(RuntimeError, match='未能返回固定站位'):
        m.collect([47], 1, out, navigate=False, hold_anchor=True)
    assert calls == [('/walk_to', {'x': 300})]*3
    manifest = json.loads((out/'manifest.json').read_text(encoding='utf-8'))
    assert not manifest['complete'] and not manifest['casts']
    assert len(manifest['anchor_recoveries']) == 3
    assert all(r['restored_pose']['x'] == 700 for r in manifest['anchor_recoveries'])


def test_anchor_can_recover_after_one_post_navigation_knockback(tmp_path, monkeypatch):
    m = module('exp_skill_sweep')
    monkeypatch.setattr(m.time, 'sleep', lambda _: None)
    def state(x):
        return {'pose': {'ok': True, 'platform': 47, 'x': x, 'feet_y': 1502}}
    states = iter([state(300), state(300), state(700), state(700), state(300)])
    monkeypatch.setattr(m, 'ready', lambda: next(states))
    calls = []
    monkeypatch.setattr(m, 'request', lambda method, path, body, **kwargs: calls.append(path) or {'ok': True})
    def reached_capture():
        raise AssertionError('Recovered before capture')
    monkeypatch.setattr(m, 'coherent_frame', reached_capture)
    with pytest.raises(AssertionError, match='Recovered before capture'):
        m.collect([47], 1, tmp_path/'eventual', navigate=False, hold_anchor=True)
    assert calls == ['/walk_to', '/walk_to']


def test_focus_loss_keeps_failed_recorder_evidence(tmp_path, monkeypatch):
    import json
    m = module('exp_skill_sweep')
    raw = tmp_path/'raw'; raw.mkdir()
    (raw/'meta.json').write_text('{"result":{"error":"lost_focus"}}', encoding='utf-8')
    payload = {'dir': str(raw), 'result': {'error': 'lost_focus'}}
    monkeypatch.setattr(m, 'call', lambda *args, **kwargs: (200, json.dumps(payload).encode(), 'application/json'))
    kept = tmp_path/'kept'
    with pytest.raises(RuntimeError, match='lost_focus'):
        m.request('POST', '/experiment', {}, error_destination=kept)
    assert (kept/'raw'/'meta.json').read_bytes() == (raw/'meta.json').read_bytes()


@pytest.mark.parametrize('initial_navigation', [True, False])
def test_failed_navigation_cannot_be_hidden_by_a_good_subsequent_pose(tmp_path, monkeypatch, initial_navigation):
    m = module('exp_skill_sweep')
    monkeypatch.setattr(m.time, 'sleep', lambda _: None)
    def state(x):
        return {'pose': {'ok': True, 'platform': 47, 'x': x, 'feet_y': 1502}}
    states = iter([state(300), state(300), state(700), state(300)])
    monkeypatch.setattr(m, 'ready', lambda: next(states))
    calls = []
    def failure(method, path, body, **kwargs):
        calls.append(path)
        return {'ok': False, 'reason': 'lost_focus'}
    monkeypatch.setattr(m, 'request', failure)
    def forbidden_capture():
        raise AssertionError('Must stop before capture or attack after failed navigation')
    monkeypatch.setattr(m, 'coherent_frame', forbidden_capture)
    with pytest.raises(RuntimeError, match='导航失败|固定站位恢复失败'):
        m.collect([47], 1, tmp_path/'failed', navigate=initial_navigation, hold_anchor=True)
    assert '/experiment' not in calls
