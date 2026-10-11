"""逐跳导航纯离线回放；动作由调用方执行，不连接游戏。"""
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.combat.costs import CostModel
from src.combat.travel import Travel
from src.topology.model import Edge, Foothold, Platform, TopologyGraph


def setup():
    cfg = load_config()
    cfg['physics']['walk_speed'] = 100
    ps = {i: Platform(i, [Foothold(i, 0, 0, 0, 400-i*100, 1000,
                                  400-i*100, 0, 0)]) for i in (1, 2, 3)}
    edges = [Edge(1, 1, 2, 'jump', 'right', (100, 100), (200, 200), .15),
             Edge(2, 2, 3, 'jump', 'right', (250, 250), (350, 350), .15)]
    graph = TopologyGraph('t', ps, [], [], edges)
    site = SimpleNamespace(id=9, platform_id=3, anchor_x=450)
    costs = CostModel(graph, cfg)
    return Travel(graph, costs, cfg), costs, site, cfg


def test_leg_budget_expires_even_when_waiting_on_rope_without_pending_hop():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    p = pose(); p['rope'] = 1
    assert travel.next_action(p, travel.leg_budget_s+100) is None
    assert travel.failure_reason == 'leg_timeout'


def test_real_local_navigation_prediction_matches_m3_target_contract():
    import json
    from src.topology.cache import from_dict
    from src.combat.sites import build_sites, load_spawns
    from src.topology.planner import find_path
    cfg = load_config()
    graph = from_dict(json.loads(open('data/maps/103010000/topology.json', encoding='utf8').read())['graph'])
    doc = json.loads(open('data/maps/103010000/map.json', encoding='utf8').read())
    sites = build_sites(load_spawns(doc, graph, cfg), graph, cfg)
    travel = Travel(graph, CostModel(graph, cfg), cfg)
    p = dict(ok=True, platform=2, x=-1773, feet_y=graph.platforms[2].surface_y_at(-1773), rope=None, grounded=True)
    travel.start(sites[3], p, 0)
    action = travel.next_action(p, 0)
    m3_plan = find_path(graph, p['platform'], p['x'], action.platform_id, cfg['physics']['walk_speed'])
    assert travel.hop['edge_id'] == m3_plan.steps[0].edge.id
    assert travel.hop['action'] == m3_plan.steps[0].edge.action


def test_different_actual_motion_edge_is_not_learned_as_predicted_edge():
    travel, costs, site, _ = setup(); travel.start(site, pose(), 0)
    travel.next_action(pose(), 0)
    travel.on_hop_result(dict(ok=True, actual_s=10, motion_steps=[dict(edge=2, action='jump', ok=True)]), 10)
    assert costs.actions == {} and costs.corrections == {}
    assert travel.events[-1]['learning_skipped'] == 'execution_path_changed'


def pose(pid=1, x=0, **kw):
    return dict(ok=True, platform=pid, x=x, feet_y=400-pid*100, rope=None, grounded=True, **kw)


def test_next_action_is_single_edge_landing_then_replans_actual_pose():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    action = travel.next_action(pose(), 0)
    assert (action.kind, action.platform_id, action.x) == ('navigate', 2, 200)
    assert travel.hop['edge_id'] == 1 and travel.hop['predicted_s'] == pytest.approx(4.1)
    assert action.timeout_s == pytest.approx(11.2)
    assert travel.next_action(pose(), .1) is None
    travel.on_hop_result(dict(ok=True, actual_s=4), 4)
    action = travel.next_action(pose(2, 240), 4)
    assert (action.kind, action.platform_id, action.x) == ('navigate', 3, 350)
    assert travel.hop['walk_px'] == 10


def test_final_walk_and_done_require_actual_goal_pose():
    travel, _, site, cfg = setup()
    travel.start(site, pose(3, 350), 0)
    action = travel.next_action(pose(3, 350), 0)
    assert (action.kind, action.platform_id, action.x) == ('walk', 3, 450)
    travel.on_hop_result(dict(ok=True, actual_s=1), 1)
    assert not travel.done
    travel.next_action(pose(3, 450-cfg['motion']['walk_tolerance']), 1)
    assert travel.done


@pytest.mark.parametrize('change,keys', [({'rope': 1}, set()), ({'platform':None}, set()),
    ({'grounded':False},set()), ({'feet_y':240},set()), ({'ok':False},set()),
    ({}, {'jump'}), ({}, {'up'}), ({}, {'down'})])
def test_interrupt_rejects_rope_air_invalid_or_vertical_input(change, keys):
    travel, _, site, _ = setup()
    p = pose(); p.update(change)
    travel.start(site, pose(), 0)
    assert not travel.can_interrupt(p, keys)


def test_safely_grounded_walk_interrupt_permitted():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    assert travel.can_interrupt(pose(), {'left'})


def test_driveby_suspension_resumes_same_leg_without_learning_or_failure():
    travel, costs, site, _ = setup()
    travel.start(site, pose(), 0)
    travel.next_action(pose(), 0)
    before = costs.predict_hop('jump', 100, 1)
    travel.suspend(2)
    travel.on_hop_result(dict(ok=False, reason='priority_attack', actual_s=2), 2.1)
    assert travel.next_action(pose(), 30) is None
    travel.resume(pose(1, 50), 30)
    assert travel.site_id == site.id and travel.driveby_casts == 1
    assert travel.elapsed_move_s(30) == pytest.approx(2)
    action = travel.next_action(pose(1, 50), 30)
    assert action.platform_id == 2 and travel.hop['walk_px'] == 50
    assert costs.predict_hop('jump', 100, 1) == before
    assert travel.failure_reason == ''


def test_driveby_cap_survives_resume_and_allows_only_hop_boundary_checks():
    travel, _, site, cfg = setup()
    travel.start(site, pose(), 0)
    for i in range(cfg['travel']['max_driveby_casts']):
        travel.next_action(pose(), i*2)
        assert travel.can_interrupt(pose(), set())
        travel.suspend(i*2+.1)
        travel.on_hop_result(dict(ok=False, reason='priority_attack'), i*2+.2)
        travel.resume(pose(), i*2+1)
    travel.next_action(pose(), 8)
    assert not travel.can_interrupt(pose(), set())
    assert travel.driveby_casts == 4


def test_leg_budget_is_finite_and_replans_do_not_extend_it():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    budget = travel.leg_budget_s
    assert budget > 0
    travel.next_action(pose(), 0)
    travel.on_hop_result(dict(ok=True, actual_s=1), 1)
    travel.next_action(pose(), 1)
    assert travel.leg_budget_s == budget
    travel.on_hop_result(dict(ok=True, actual_s=1), 2)
    assert travel.next_action(pose(), budget+.01) is None
    assert travel.failure_reason == 'leg_timeout' and not travel.done


def test_hop_timeout_censored_learning_and_failed_leg():
    travel, costs, site, _ = setup()
    travel.start(site, pose(), 0)
    action = travel.next_action(pose(), 0)
    p = travel.hop['predicted_s']
    travel.on_hop_result(dict(ok=False, reason='action_timeout', actual_s=999), action.timeout_s)
    assert travel.failure_reason == 'action_timeout'
    assert costs.predict_hop('jump', 100, 1) == pytest.approx(.8*p+.2*action.timeout_s)
    assert travel.next_action(pose(), action.timeout_s) is None


def test_stop_cannot_resume_or_emit_next_action():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    travel.next_action(pose(), 0)
    travel.stop(1)
    travel.on_hop_result(dict(ok=False, reason='cancelled'), 2)
    travel.resume(pose(), 3)
    assert travel.next_action(pose(), 3) is None
    assert travel.failure_reason == 'stopped'


def test_invalid_pose_and_unreachable_do_not_emit_navigation():
    travel, _, site, _ = setup()
    travel.start(site, pose(3, 450), 0)
    assert travel.next_action({'ok':False}, 0) is None and not travel.done
    travel.start(SimpleNamespace(id=10, platform_id=99, anchor_x=100), pose(), 0)
    assert travel.next_action(pose(), 0) is None
    assert travel.failure_reason == 'unreachable'


def test_false_platform_snap_does_not_mark_done_or_allow_interrupt():
    travel, _, site, _ = setup()
    p = pose(3, 450); p['feet_y'] = 150
    travel.start(site, p, 0)
    travel.next_action(p, 0)
    assert not travel.done
    p = pose(); p.pop('grounded')
    assert not travel.can_interrupt(p, set())


def test_suspending_after_cap_does_not_reset_budget_or_increment_count():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    travel.driveby_casts = 4
    travel.next_action(pose(), 0)
    travel.suspend(1)
    assert travel.driveby_casts == 4
    assert travel.elapsed_move_s(2) == 2


def test_next_action_waits_for_ground_and_rope_release():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    for change in ({'grounded':False}, {'rope':1}):
        p = pose(); p.update(change)
        assert travel.next_action(p, 0) is None


def test_suspended_late_success_result_is_not_learned_or_called_arrival():
    travel, costs, site, _ = setup()
    travel.start(site, pose(), 0)
    travel.next_action(pose(), 0)
    p = costs.predict_hop('jump', 100, 1)
    travel.suspend(1)
    travel.on_hop_result(dict(ok=True, actual_s=10), 10)
    assert costs.predict_hop('jump', 100, 1) == p
    assert not travel.done and travel.failure_reason == ''


def test_after_cap_boundary_cast_pauses_budget_once_then_moves_on():
    travel, _, site, _ = setup()
    travel.start(site, pose(), 0)
    travel.driveby_casts = 4
    assert travel.can_interrupt(pose(), set())
    travel.suspend(1)
    assert travel.next_action(pose(), 20) is None
    assert travel.elapsed_move_s(20) == 1
    travel.resume(pose(), 20)
    assert travel.driveby_casts == 4
    assert not travel.can_interrupt(pose(), set())
    action = travel.next_action(pose(), 20)
    assert action.kind == 'navigate'
    assert not travel.can_interrupt(pose(), set())
    travel.on_hop_result(dict(ok=True, actual_s=1), 21)
    assert travel.can_interrupt(pose(2, 200), set())
