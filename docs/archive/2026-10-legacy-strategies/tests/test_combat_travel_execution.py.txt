"""M5真实动作线程的导航/最终走位衔接；内存运动，不作为实机证据。"""
import time
from types import SimpleNamespace

import pytest

from src.combat.loop import CombatLoop
from src.combat.models import CombatAction
from tests.combat.test_combat_dynamic import scene, frame, finish

def execution_scene(tmp_path):
    l, c = scene(tmp_path)
    l._submit = CombatLoop._submit.__get__(l)
    return l, c


def execute(l, action, owner):
    l._submit(action, owner, time.perf_counter())
    l.worker.join(2)
    assert not l.worker.is_alive()
    result = l._result
    l._poll_worker(time.perf_counter())
    return result


def test_intermediate_travel_navigation_returns_without_forcing_predicted_landing_x(tmp_path):
    l, c = execution_scene(tmp_path)
    calls = []
    c.navigator.navigate = lambda pid: SimpleNamespace(ok=True, reason='', steps=[])
    def walk(x, **kw):
        calls.append(x)
        return False  # 实际已落到平台，但预测落点较远，原剩余预算不足。
    c.motion.walk_to_x = walk
    try:
        r = execute(l, CombatAction('navigate', 1, 200, timeout_s=6), 'travel')
        assert r['ok'] is True
        assert calls == []
        assert 'walk_start' not in r['timing']
        assert not l.patrol.visited
    finally:
        l.stop_session()


def test_navigation_completed_inside_budget_is_not_failed_by_exhausted_post_navigation_walk(tmp_path, monkeypatch):
    l, c = execution_scene(tmp_path)
    clock = [100.]
    import src.combat.loop as module
    monkeypatch.setattr(module.time, 'perf_counter', lambda: clock[0])
    def navigate(pid):
        clock[0] = 105.999
        return SimpleNamespace(ok=True, reason='', steps=[])
    c.navigator.navigate = navigate
    c.motion.walk_to_x = lambda *a, **kw: False
    try:
        r = execute(l, CombatAction('navigate', 1, 200, timeout_s=6), 'travel')
        assert r['ok'] is True
    finally:
        l.stop_session()


@pytest.mark.parametrize('owner', ['combat', 'patrol', 'rope_recovery'])
def test_non_travel_navigation_keeps_required_endpoint_walk(tmp_path, owner):
    l, c = execution_scene(tmp_path)
    calls = []
    c.motion.walk_to_x = lambda x, **kw: calls.append(x) or True
    try:
        assert execute(l, CombatAction('navigate', 1, 200), owner)['ok']
        assert calls == [200]
    finally:
        l.stop_session()


def test_travel_final_walk_still_requires_success(tmp_path):
    l, c = execution_scene(tmp_path)
    calls = []
    c.motion.walk_to_x = lambda x, **kw: calls.append(x) or False
    try:
        r = execute(l, CombatAction('walk', 1, 200), 'travel')
        assert r['ok'] is False and calls == [200]
    finally:
        l.stop_session()


def test_failed_navigation_cannot_be_promoted_to_success_or_start_walk(tmp_path):
    l, c = execution_scene(tmp_path)
    calls = []
    c.navigator.navigate = lambda pid: SimpleNamespace(ok=False, reason='nav_failed', steps=[])
    c.motion.walk_to_x = lambda x, **kw: calls.append(x) or True
    try:
        r = execute(l, CombatAction('navigate', 1, 200), 'travel')
        assert r['ok'] is False and r['reason'] == 'nav_failed' and calls == []
    finally:
        l.stop_session()


def test_failed_hop_event_survives_immediate_site_rotation(tmp_path):
    l, c = scene(tmp_path)
    t = l._session_started
    try:
        frame(c, t, mobs=())
        l._select_site(1, c.snapshot['pose'], t, 'debt')
        action = l.travel.next_action(c.snapshot['pose'], t)
        l._submit(action, 'travel', t)
        finish(l, {'ok': False, 'reason': 'action_timeout'})
        l._poll_worker(t+7)
        # 调度在同一tick立刻选下个点；Travel.start会清空旧事件队列。
        l._select_site(0, c.snapshot['pose'], t+7, 'failure')
        l._dynamic_events()
        events = [e for e in l.events if e.get('kind') == 'leg_hop']
        assert len(events) == 1
        assert events[0]['site_id'] == 1
        assert events[0]['ok'] is False and events[0]['reason'] == 'action_timeout'
        assert all(s.clear_count == 0 for s in l.memory.spawn_states.values())
    finally:
        l.stop_session()
