"""导航请求可能多边重试；有界预算离线回放，不作实机成功证据。"""
import pytest

from tests.combat.test_combat_dynamic import scene
from tests.combat.test_combat_travel import setup, pose


def bounded():
    travel, costs, site, cfg = setup()
    travel.navigation_timeout_s = cfg['combat']['stuck_timeout_s']
    return travel, costs, site, cfg


def test_navigation_can_spend_retry_time_within_original_leg_budget():
    travel, _, site, cfg = bounded()
    travel.start(site, pose(), 0)
    budget = travel.leg_budget_s
    action = travel.next_action(pose(), 0)
    assert action.timeout_s == pytest.approx(min(cfg['combat']['stuck_timeout_s'], budget))
    assert action.timeout_s > travel._timeout(travel.hop['predicted_s'])
    travel.on_hop_result(dict(ok=True, actual_s=10.71,
        motion_steps=[dict(edge=9, action='walk_off'), dict(edge=10, action='down_jump')]), 10.71)
    next_action = travel.next_action(pose(2, 240), 10.71)
    assert next_action.timeout_s == pytest.approx(min(cfg['combat']['stuck_timeout_s'], budget-10.71))
    assert travel.leg_budget_s == budget


def test_navigation_is_capped_at_existing_recovery_limit_even_with_long_leg():
    travel, _, site, cfg = bounded()
    site.anchor_x = 900
    travel.start(site, pose(), 0)
    assert travel.leg_budget_s > cfg['combat']['stuck_timeout_s']
    assert travel.next_action(pose(), 0).timeout_s == cfg['combat']['stuck_timeout_s']


def test_final_walk_still_uses_nominal_timeout_with_retry_mode_enabled():
    travel, _, site, _ = bounded()
    travel.start(site, pose(3, 350), 0)
    action = travel.next_action(pose(3, 350), 0)
    assert action.kind == 'walk'
    assert action.timeout_s == pytest.approx(travel._timeout(travel.hop['predicted_s']))


def test_retry_budget_never_extends_leg_after_suspension_or_replan():
    travel, _, site, _ = bounded()
    travel.start(site, pose(), 0)
    budget = travel.leg_budget_s
    travel.next_action(pose(), 0)
    travel.suspend(2)
    travel.on_hop_result(dict(ok=False, reason='priority_attack'), 2.1)
    travel.resume(pose(1, 50), 100)
    action = travel.next_action(pose(1, 50), 100)
    assert action.timeout_s <= budget-2
    assert travel.leg_budget_s == budget
    travel.on_hop_result(dict(ok=False, reason='action_timeout'), 100+action.timeout_s)
    assert travel.failure_reason == 'action_timeout' and not travel.done


def test_only_explicit_three_anchor_receives_bounded_navigation_budget(tmp_path, monkeypatch):
    l, c = scene(tmp_path)
    l.stop_session()
    import src.combat.loop as module
    # 调度几何与预算注入互不依赖；避免这个两平台夹具要求三锚点。
    monkeypatch.setattr(module, 'build_triangle_route', lambda *a: object())
    def scheduler(*args):
        l.scheduler.status = lambda: {}
        return l.scheduler
    monkeypatch.setattr(module, 'ThreeAnchorScheduler', scheduler)
    try:
        l.start_session(True, strategy='three_anchor')
        assert getattr(l.travel, 'navigation_timeout_s', None) == c.cfg['combat']['stuck_timeout_s']
        l.stop_session()
        l.start_session(True)
        assert l.travel.navigation_timeout_s is None
    finally:
        l.stop_session()
