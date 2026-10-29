"""扫荡成本学习的离线回归，不作为实机验收证据。"""
from unittest.mock import Mock

import pytest

from tests.combat.test_combat_costs import model
from src.combat.sweep.learning import SweepLearning, record_sweep_result
from src.combat.sweep.route import SweepPoint


def test_motion_steps_record_actual_edges_and_alignment_distance():
    costs, _, _ = model()
    costs.record_hop = Mock()
    result = {'motion_steps': [
        {'edge': 1, 'action': 'jump', 'elapsed': 5., 'ok': True},
        {'edge': 2, 'action': 'climb_up', 'elapsed': 8., 'ok': False}]}
    assert record_sweep_result(costs, result, kind='navigate', start_pid=1, start_x=0) == 2
    assert costs.record_hop.call_args_list[0].args == ('jump', 1, 4.1, 5., True)
    assert costs.record_hop.call_args_list[1].args == ('climb_up', 2, 6.5, 8., False)


def test_failed_step_does_not_assume_landing_for_retry():
    costs, _, _ = model()
    costs.record_hop = Mock()
    result = {'motion_steps': [
        {'edge': 1, 'action': 'jump', 'elapsed': 5., 'ok': False},
        {'edge': 1, 'action': 'jump', 'elapsed': 4., 'ok': True}]}
    record_sweep_result(costs, result, kind='navigate', start_pid=1, start_x=0)
    assert costs.record_hop.call_args_list[1].args[2] == 3.1


def test_walk_learns_only_motion_timing():
    costs, _, _ = model()
    costs.record_hop = Mock()
    assert record_sweep_result(costs, {'ok': True, 'actual_s': 50,
        'timing': {'walk_start': 10., 'walk_end': 13.}},
        kind='walk', start_x=0, goal_x=200) == 1
    costs.record_hop.assert_called_once_with(None, None, 2., 3., True)


@pytest.mark.parametrize('step', [
    {'edge': 999, 'action': 'jump', 'elapsed': 3., 'ok': True},
    {'edge': 1, 'action': 'walk', 'elapsed': 3., 'ok': True},
    {'edge': 1, 'action': 'jump', 'elapsed': float('nan'), 'ok': True},
    {'edge': 1, 'action': 'jump', 'elapsed': -1., 'ok': True},
    {'edge': 1, 'action': 'jump', 'elapsed': 2.},
])
def test_invalid_motion_steps_do_not_pollute_costs(step):
    costs, _, _ = model()
    assert record_sweep_result(costs, {'motion_steps': [step]}, kind='navigate') == 0
    assert not costs.actions


def test_cancelled_walk_does_not_learn_partial_distance():
    costs, _, _ = model()
    assert record_sweep_result(costs, {'ok': False, 'reason': 'priority_attack',
        'timing': {'walk_start': 1, 'walk_end': 2}},
        kind='walk', start_x=0, goal_x=200) == 0


def test_cache_loaded_and_snapshot_are_isolated(tmp_path):
    path = tmp_path/'costs.json'
    costs, _, _ = model(path)
    assert not costs.cache_loaded
    old_digest = costs.digest()
    snapshot = costs.snapshot()
    costs.record_hop('jump', 1, 3.1, 6.2, True)
    assert costs.digest() != old_digest
    assert snapshot.digest() == old_digest
    assert snapshot.path is None
    costs.save()
    assert model(path)[0].cache_loaded
    assert not model(path, 'another-map')[0].cache_loaded


def test_calibration_and_rebuild_require_boundary_and_samples():
    costs, _, cfg = model()
    learning = SweepLearning(costs, cfg)
    points = [SweepPoint(1, 0), SweepPoint(1, 100)]
    baseline = learning.ring_seconds(points)
    assert learning.calibrating(0)
    assert not learning.calibrating(1)
    costs.predict_leg = Mock(return_value=100.)
    assert not learning.should_rebuild(points, baseline, at_boundary=True)
    for _ in range(3):
        costs.record_hop('jump', 1, costs.predict_hop('jump', 0, 1), 6., True)
    assert not learning.should_rebuild(points, baseline, at_boundary=False)
    assert learning.should_rebuild(points, baseline, at_boundary=True)


def test_loaded_cache_skips_calibration_and_config_can_disable(tmp_path):
    costs, _, cfg = model(tmp_path/'costs.json')
    costs.save()
    warm, _, _ = model(tmp_path/'costs.json')
    assert not SweepLearning(warm, cfg).calibrating(0)
    cfg['sweep']['calibration_laps'] = 0
    assert not SweepLearning(costs, cfg).calibrating(0)
def test_short_ring_unchanged_cost_does_not_request_rebuild():
    from src.combat.costs import CostModel
    from src.combat.sweep.route import SweepPoint
    from src.combat.sweep.learning import SweepLearning
    from src.common.config import load_config
    from tests.combat.test_combat import graph
    cfg = load_config()
    model = CostModel(graph(), cfg)
    for _ in range(3):
        predicted = model.predict_hop('jump', 0., 1)
        model.record_hop('jump', 1, predicted, predicted, True)
    assert not SweepLearning(model, cfg).should_rebuild([SweepPoint(1, 100.)],
        cfg['sweep']['min_loop_s'], at_boundary=True)
