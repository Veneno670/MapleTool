"""动态主循环合成回放；动作仅采集，不控制真实游戏。"""
import time
from types import SimpleNamespace

import pytest

from src.combat.loop import CombatLoop
from src.combat.models import CombatAction
from src.combat.sites import WorkSite, SpawnPoint
from src.combat.view import ViewRect
from tests.test_combat import mob, perception
from tests.test_combat_integration import TestCore


def scene(tmp_path):
    core = TestCore(tmp_path)
    core.cfg['patrol']['mode'] = 'dynamic'
    core.cfg['sites']['leash_px'] = 100
    core.map_doc = {'life': [dict(type='m', x=200, cy=100, fh=1, rx0=150, rx1=250),
                              dict(type='m', x=850, cy=200, fh=2, rx0=800, rx1=900)]}
    loop = CombatLoop(core, core.map_doc, hp_reader=lambda: (1344, 1344))
    loop.start_session(True)
    loop.dispatched = []
    def submit(action, owner, now):
        loop.dispatched.append((action, owner, now))
        loop.worker = SimpleNamespace(is_alive=lambda: True)
        loop._owner, loop._action_kind = owner, action.kind
        loop._action_started, loop._action_timeout = now, action.timeout_s
        loop._action_platform, loop._action_x = action.platform_id, action.x
        loop._cancel_reason = ''
    loop._submit = submit
    return loop, core


def frame(core, t, mobs=(), pid=1, x=100):
    core.snapshot = perception(mobs, pid, x, t)
    core.snapshot['pose']['grounded'] = True
    core.snapshot['player']['feet'] = (653, 412)


def finish(loop, result):
    loop.worker = SimpleNamespace(is_alive=lambda: False)
    loop._result = result


def arrived(loop, core, t, site_id=0):
    site = loop.sites[site_id]
    loop._select_site(site_id, core.snapshot['pose'], t, 'utility')
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.travel.next_action(core.snapshot['pose'], t)
    loop._dynamic_arrived(t)
    return site


def test_dynamic_initializes_all_modules_and_truthful_debt_status(tmp_path):
    loop, core = scene(tmp_path)
    status = loop.status()
    assert status['mode'] == 'dynamic'
    assert status['planned_spawn_count'] == 2
    assert status['spawn_cleared_count'] == 0
    assert len(status['debt']) == 2
    assert loop.memory and loop.scheduler and loop.costs and loop.travel
    loop.stop_session()


def test_dynamic_dwell_timeout_advances_occluded_debt_site_without_fake_clear(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    loop._site_started = t-61.
    for state in loop.memory.spawn_states.values():
        state.last_cleared = t-200.
    loop.memory.observe = lambda *args: None
    loop.memory.site_states[site.id].visible_fraction = .7448
    loop.scheduler.tour = [0, 1]
    loop.scheduler._tour_active = True
    loop.scheduler._tour_owed = set(loop.memory.spawn_states)
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop._site_id == 1
    assert loop.site_state == 'travel'
    assert all(state.clear_count == 0 for state in loop.memory.spawn_states.values())
    assert any(e['kind'] == 'site_dwell_timeout' for e in loop.events)
    loop.stop_session()


def test_dynamic_no_debt_recent_kill_can_stay_beyond_dwell_limit(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    loop._site_started = t-61.
    loop.memory.observe = lambda *args: None
    loop.memory.site_states[site.id].last_kill = t-1.
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop._site_id == site.id
    assert not any(e['kind'] == 'site_dwell_timeout' for e in loop.events)
    loop.stop_session()


def test_dynamic_owed_dwell_limit_advances_even_with_recent_kill(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    loop._site_started = t-61.
    for state in loop.memory.spawn_states.values():
        state.last_cleared = t-200.
    loop.memory.observe = lambda *args: None
    loop.memory.site_states[site.id].last_kill = t-1.
    loop.scheduler.tour = [0, 1]
    loop.scheduler._tour_active = True
    loop.scheduler._tour_owed = set(loop.memory.spawn_states)
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop._site_id == 1
    assert all(state.clear_count == 0 for state in loop.memory.spawn_states.values())
    loop.stop_session()


def test_dynamic_dwell_timeout_waits_for_active_action_to_finish(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    loop._site_started = t-61.
    for state in loop.memory.spawn_states.values():
        state.last_cleared = t-200.
    loop.memory.observe = lambda *args: None
    loop.scheduler.tour = [0, 1]
    loop.scheduler._tour_active = True
    loop.scheduler._tour_owed = set(loop.memory.spawn_states)
    loop._submit(CombatAction('walk', site.platform_id, site.anchor_x), 'combat', t)
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop._site_id == site.id
    assert not any(e['kind'] == 'site_dwell_timeout' for e in loop.events)
    loop.stop_session()


def test_dynamic_dwell_limit_does_not_rotate_before_sixty_seconds(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    loop._site_started = t-59.999
    for state in loop.memory.spawn_states.values():
        state.last_cleared = t-200.
    loop.memory.observe = lambda *args: None
    loop.scheduler.tour = [0, 1]
    loop.scheduler._tour_active = True
    loop.scheduler._tour_owed = set(loop.memory.spawn_states)
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop._site_id == site.id
    assert loop.scheduler.tour == [0, 1]
    assert not any(e['kind'] == 'site_dwell_timeout' for e in loop.events)
    loop.stop_session()


def test_dynamic_clamps_same_layer_chase_to_work_window(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter()
    site = arrived(loop, core, t)
    far = mob(7, site.anchor_x+1500, pid=site.platform_id, in_range=False)
    frame(core, t+.2, [far], site.platform_id, site.anchor_x)
    loop.tick(t+.2)
    assert not any(a.kind == 'navigate' for a, _, _ in loop.dispatched)
    for a, _, _ in loop.dispatched:
        if a.kind == 'walk':
            assert site.window[0] <= a.x <= site.window[1]
            assert abs(a.x-site.anchor_x) <= 480
    loop.stop_session()


def test_dynamic_recovery_action_clamped_on_current_site_not_neighbor(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter(); site = arrived(loop, core, t)
    action = loop._site_action(CombatAction('navigate', 2, 2000, 9), core.snapshot)
    assert action.kind == 'walk' and action.platform_id == site.platform_id
    assert site.window[0] <= action.x <= site.window[1]
    loop.stop_session()


def test_dynamic_arrival_does_not_clear_spawn_debt(tmp_path):
    loop, core = scene(tmp_path)
    t = time.perf_counter(); before = [s.last_cleared for s in loop.memory.spawn_states.values()]
    arrived(loop, core, t)
    assert before == [s.last_cleared for s in loop.memory.spawn_states.values()]
    assert loop.status()['spawn_cleared_count'] == 0
    loop.stop_session()


def test_dynamic_driveby_reclaims_motion_then_casts_and_resumes_during_cooldown(tmp_path):
    loop, core = scene(tmp_path)
    core.cfg['combat']['attack_mode'] = 'tap'
    loop.fsm.interval_s = loop.caster.interval_s
    t = time.perf_counter(); frame(core, t)
    target = loop.sites[-1]
    loop._select_site(target.id, core.snapshot['pose'], t, 'debt')
    move = loop.travel.next_action(core.snapshot['pose'], t)
    loop._submit(move, 'travel', t)
    frame(core, t+.2, [mob(99)])
    loop.tick(t+.2)
    assert loop._cancel_reason == 'priority_attack'
    assert not any(a.kind == 'cast' for a, _, _ in loop.dispatched)
    finish(loop, dict(ok=False, reason='cancelled'))
    frame(core, t+.4, [mob(99)])
    loop.tick(t+.4)
    assert loop.dispatched[-1][0].kind == 'cast'
    finish(loop, dict(ok=True, cast_time=t+.4, track_ids=[99]))
    frame(core, t+.6, [mob(99)])
    loop.tick(t+.6)
    assert loop.dispatched[-1][1] == 'travel'
    assert loop.travel.site_id == target.id
    assert loop.fsm.state.value == 'cooldown'
    assert loop.scheduler.failures == {}
    assert any(e['kind'] == 'leg_resumed' for e in loop.events)
    loop.stop_session()


@pytest.mark.parametrize('unsafe', ['rope', 'air', 'vertical', 'rope_top'])
def test_dynamic_driveby_never_interrupts_unsafe_motion(tmp_path, unsafe):
    from src.topology.model import LadderRope
    loop, core = scene(tmp_path); t = time.perf_counter(); frame(core, t)
    target = loop.sites[-1]
    loop._select_site(target.id, core.snapshot['pose'], t, 'utility')
    loop._submit(loop.travel.next_action(core.snapshot['pose'], t), 'travel', t)
    frame(core, t+.2, [mob(99)])
    if unsafe == 'rope': core.snapshot['pose']['rope'] = 1
    if unsafe == 'air': core.snapshot['pose']['grounded'] = False
    if unsafe == 'vertical': core.driver.active.add('up')
    if unsafe == 'rope_top': core.motion.graph.ropes.append(LadderRope(1, 100, 100, 300, False, True))
    loop.tick(t+.2)
    assert loop._cancel_reason == ''
    assert not any(a.kind == 'cast' for a, _, _ in loop.dispatched)
    loop.stop_session()


def test_dynamic_cross_layer_kill_clears_unique_neighbor_debt(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    m = mob(88, 850, pid=2)
    frame(core, t, [m], x=850)
    loop.tick(t)
    frame(core, t+.2, [dict(m, action='die1')], x=850)
    loop.tick(t+.2)
    assert loop.memory.spawn_states[1].kill_clear_count == 1
    assert any(e.get('reason') == 'cross_layer_kill' for e in loop.events)
    loop.stop_session()


def test_dynamic_all_sites_failure_cooldown_camps_and_does_not_stop(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); frame(core, t)
    for site in loop.sites:
        for _ in range(3): loop.scheduler.on_nav_failure(site.id, t)
    loop.tick(t+.2)
    assert loop.running and loop.status()['site_state'] == 'camp'
    assert loop.status()['sched_reason'] == 'camp'
    loop.stop_session()


def test_dynamic_debt_forces_tour_even_with_recent_local_kill(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    for st in loop.memory.spawn_states.values(): st.last_cleared = t
    neighbor = loop.sites[-1]
    owed = next(iter(neighbor.hittable))
    loop.memory.spawn_states[owed].last_cleared = t-111
    loop.memory.site_states[site.id].last_kill = t
    frame(core, t+.2, pid=site.platform_id, x=site.anchor_x)
    # 无屏幕脚底时不构造空区证明，确保此测试仅检验欠债派发。
    core.snapshot['player'].pop('feet')
    loop.tick(t+.2)
    assert loop.travel.site_id == neighbor.id
    assert loop.status()['sched_reason'] == 'debt'
    loop.stop_session()


def test_dynamic_external_stop_cannot_resume_suspended_leg(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); frame(core, t)
    target = loop.sites[-1]; loop._select_site(target.id, core.snapshot['pose'], t, 'utility')
    loop.travel.suspend(t)
    core.executor.cancel.set(); loop.tick(t+.2)
    core.executor.cancel.clear(); loop.travel.resume(core.snapshot['pose'], t+.4)
    assert not loop.running and loop.travel.next_action(core.snapshot['pose'], t+.4) is None


def test_dynamic_invalid_frame_breaks_empty_confirmation(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    frame(core, t, pid=site.platform_id, x=site.anchor_x)
    loop.tick(t)
    assert loop.memory.site_states[site.id].last_empty_since is not None
    core.snapshot['stale'] = True
    loop.tick(t+.2)
    assert loop.memory.site_states[site.id].last_empty_since is None
    loop.stop_session()


@pytest.mark.parametrize('mode,flag,count', [('platform', True, 1), ('full_spawn', False, 2)])
def test_explicit_legacy_mode_overrides_boolean_without_changing_old_assertions(tmp_path, mode, flag, count):
    core = TestCore(tmp_path); core.cfg['patrol'].update(mode=mode, full_spawn_route=flag)
    core.map_doc = dict(life=[dict(type='m', fh=1, x=200, cy=100), dict(type='m', fh=1, x=800, cy=100)])
    loop = CombatLoop(core, core.map_doc, hp_reader=lambda: (1344, 1344))
    loop.start_session(True)
    assert len(loop.patrol.route) == count
    assert loop.memory is None
    loop.stop_session()


def test_default_mode_becomes_dynamic_after_integration():
    from src.common.config import load_config
    assert load_config()['patrol']['mode'] == 'dynamic'


def test_cross_layer_approach_uses_work_platform_even_without_path_to_monster_layer(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    site = arrived(loop, core, t, len(loop.sites)-1)
    core.motion.graph.edges.clear()
    m = mob(91, 850, pid=2, in_range=False)
    m['world_bbox'] = (819, 149, 62, 51)
    frame(core, t+.2, [m], site.platform_id, site.anchor_x)
    loop.tick(t+.2)
    assert loop.dispatched and loop.dispatched[-1][0].kind == 'walk'
    assert loop.dispatched[-1][0].platform_id == site.platform_id
    assert site.window[0] <= loop.dispatched[-1][0].x <= site.window[1]
    loop.stop_session()


def test_real_p50_recovery_and_chase_requests_never_leave_400px_window(tmp_path):
    import json
    from src.topology.cache import from_dict
    core = TestCore(tmp_path); core.cfg['patrol']['mode'] = 'dynamic'
    core.motion.graph = from_dict(json.loads(open('data/maps/103010000/topology.json', encoding='utf8').read())['graph'])
    core.map_doc = json.loads(open('data/maps/103010000/map.json', encoding='utf8').read())
    loop = CombatLoop(core, core.map_doc, hp_reader=lambda: (1344, 1344)); loop.start_session(True)
    site = next(s for s in loop.sites if s.platform_id == 50)
    loop._site_id, loop.site_state = site.id, 'engage'
    y = core.motion.graph.platforms[50].surface_y_at(site.anchor_x)
    view = dict(pose=dict(x=site.anchor_x, feet_y=y, platform=50, ok=True), mobs=[])
    for dx in (-1500, 1500):
        action = loop._site_action(CombatAction('walk', 50, site.anchor_x+dx), view)
        assert site.window[0] <= action.x <= site.window[1]
        assert abs(action.x-site.anchor_x) <= 400
    loop.stop_session()


def test_camp_without_site_still_casts_in_range_during_failure_cooldown(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    for site in loop.sites:
        for _ in range(3): loop.scheduler.on_nav_failure(site.id, t)
    frame(core, t+.2, [mob(99)])
    loop.tick(t+.2)
    assert loop.dispatched[-1][0].kind == 'cast'
    assert loop.site_state == 'camp' and loop._site_id is None
    assert len(loop.scheduler.cooldown_until) == len(loop.sites)
    loop.stop_session()


def test_dynamic_valid_recovery_frame_cancels_walk_after_platform_changed(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    loop._submit(CombatAction('walk', 1, 200), 'recovery', t)
    frame(core, t+.2, pid=2, x=100)
    loop.tick(t+.2)
    assert loop._cancel_reason == 'recovery_pose_changed'
    loop.stop_session()


def test_dynamic_fallen_site_uses_travel_to_return_instead_of_wrong_platform_walk(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    frame(core, t+.2, pid=2, x=100)
    loop.tick(t+.2)
    assert loop.dispatched[-1][1] == 'travel'
    assert loop.dispatched[-1][0].kind == 'navigate'
    assert loop.travel.site_id == site.id
    assert loop.site_state == 'travel'
    loop.stop_session()


def test_dynamic_engage_walk_is_cancelled_when_its_source_platform_changes(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); arrived(loop, core, t)
    loop._submit(CombatAction('walk', 1, 200), 'combat', t)
    frame(core, t+.2, pid=2, x=100)
    loop.tick(t+.2)
    assert loop._cancel_reason == 'site_pose_changed'
    assert not any(a.kind == 'cast' for a, _, _ in loop.dispatched)
    loop.stop_session()


def test_dynamic_low_visibility_returns_to_anchor_inside_window(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    frame(core, t+.2, pid=site.platform_id, x=site.window[1])
    core.snapshot['player']['feet'] = (1500, 412)
    loop.tick(t+.2)
    assert loop.memory.site_states[site.id].visible_fraction < .8
    assert loop.dispatched[-1][1] == 'site_return'
    action = loop.dispatched[-1][0]
    assert action.kind == 'walk' and action.x == site.anchor_x
    assert site.window[0] <= action.x <= site.window[1]
    loop.stop_session()


def test_dynamic_low_visibility_at_anchor_scans_without_clearing_spawn(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    frame(core, t+.2, pid=site.platform_id, x=site.anchor_x)
    core.snapshot['player']['feet'] = (1300, 412)
    loop.tick(t+.2)
    action, owner, _ = loop.dispatched[-1]
    assert owner == 'site_return' and action.kind == 'walk'
    assert site.window[0] <= action.x <= site.window[1] and action.x != site.anchor_x
    assert loop.status()['spawn_cleared_count'] == 0
    loop.stop_session()


def test_dynamic_observation_walk_is_reclaimed_before_priority_cast(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    loop._submit(CombatAction('walk', site.platform_id, site.window[1]), 'site_return', t)
    frame(core, t+.2, [mob(99)], pid=site.platform_id, x=site.anchor_x)
    loop.tick(t+.2)
    assert loop._cancel_reason == 'priority_attack'
    assert not any(a.kind == 'cast' for a, _, _ in loop.dispatched)
    finish(loop, {'ok': False, 'reason': 'cancelled'})
    frame(core, t+.4, [mob(99)], pid=site.platform_id, x=site.anchor_x)
    loop.tick(t+.4)
    assert loop.dispatched[-1][0].kind == 'cast' and loop._owner == 'combat'
    loop.stop_session()


def test_debt_status_preserves_historical_peak_after_clear(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    loop._status_now = t
    for s in loop.memory.spawn_states.values(): s.last_cleared = t
    loop.memory.spawn_states[0].max_interval = 181.
    assert loop.status()['max_debt_age_s'] == 181.
    assert loop.status()['current_max_debt_age_s'] == 0.
    loop.stop_session()


def test_dynamic_recovered_player_reclaims_recovery_walk_for_in_range_cast(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter(); site = arrived(loop, core, t)
    loop._submit(CombatAction('walk', site.platform_id, site.window[1]), 'recovery', t)
    frame(core, t+.2, [mob(99)], pid=site.platform_id, x=site.anchor_x)
    loop.tick(t+.2)
    assert loop._cancel_reason == 'priority_attack'
    assert not any(a.kind == 'cast' for a, _, _ in loop.dispatched)
    loop.stop_session()


def test_camp_without_site_can_avoid_rope_top_before_casting(tmp_path):
    loop, core = scene(tmp_path); t = time.perf_counter()
    core.motion.graph.ropes.append(SimpleNamespace(x=100, y1=100))
    for site in loop.sites:
        for _ in range(3): loop.scheduler.on_nav_failure(site.id, t)
    frame(core, t+.2, [mob(99)], x=100)
    loop.tick(t+.2)
    action, owner, _ = loop.dispatched[-1]
    assert owner == 'combat' and action.kind == 'walk' and action.platform_id == 1
    assert abs(action.x-100) >= core.cfg['motion']['rope_clear_px']
    platform = core.motion.graph.platforms[1]
    assert platform.x_min+core.cfg['motion']['edge_margin'] <= action.x <= platform.x_max-core.cfg['motion']['edge_margin']
    assert loop._site_id is None and loop.site_state == 'camp'
    loop.stop_session()
