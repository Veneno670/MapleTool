"""Offline fall recovery: real route/ground/state logic with an in-memory motion sink."""
from dataclasses import replace
import time

import pytest

from src.combat.grounding import GroundMonitor
from src.combat.loop import CombatLoop
from src.combat.models import CombatAction
from tests.test_anchor_patrol import anchor_scene
from tests.test_patrol_route_loop import frame, finish, kinds, scene, route_obj, three_platforms
from src.topology.model import Edge, Foothold, Platform
from tests.test_combat import mob


def setup_return(tmp_path, mode='anchor', **kwargs):
    loop, core = (anchor_scene(tmp_path, **kwargs) if mode == 'anchor' else scene(tmp_path, **kwargs))
    loop.ground = GroundMonitor(loop.cfg)
    loop._grounded = lambda: loop.ground.update(core.navigation_pose, core.snapshot['timestamp'])
    return loop, core


def tick(loop, core, now, *, pid=2, x=500., found=True, **changes):
    frame(core, now, pid=pid, x=x)
    core.snapshot['player'] = dict(found=found, reason='' if found else 'name_and_medal_occluded')
    if changes:
        core.navigation_pose = replace(core.navigation_pose, **changes)
    loop.tick(now)


def fall(loop, core, t):
    for i in range(5):
        tick(loop, core, t+i*.1)
    for i in range(1, 9):
        tick(loop, core, t+.4+i*.1, pid=1, x=50., found=False)
    # An old patrol walk may still be finishing cancellation.
    if loop.worker and loop._cancel_reason == 'patrol_off_route':
        finish(loop, False, 'patrol_off_route')
        tick(loop, core, t+1.3, pid=1, x=50., found=False)
    return t+1.3


@pytest.mark.parametrize('mode', ['anchor', 'single'])
def test_occluded_fall_starts_navigation_and_survives_visual_timeout(tmp_path, mode):
    loop, core = setup_return(tmp_path, mode)
    try:
        t = time.perf_counter()
        fall(loop, core, t)
        assert 'patrol_off_route' in kinds(loop)
        event = next(e for e in loop.events if e['kind'] == 'patrol_off_route')
        assert event['budget_s'] == 60.
        action, owner = loop.dispatched[-1]
        assert action.kind == 'navigate' and action.platform_id == 2
        assert action.timeout_s > 59.
        for i in range(14, 302):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        assert loop.running and not loop.caster.holding
        assert loop.fsm.stats.total_casts == 0
        assert loop.status()['sweep']['patrol_route']['returning']
    finally:
        loop.stop_session()


def test_anchor_returns_to_center_then_waits_for_visual_reacquisition(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter(); fall(loop, core, t)
        for i in range(14, 61):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        finish(loop, True)
        for i in range(61, 67):
            tick(loop, core, t+i*.1, x=300., found=False)
        action, _ = loop.dispatched[-1]
        assert action.kind == 'walk' and action.platform_id == 2 and action.x == 500.
        finish(loop, True)
        for i in range(67, 72):
            tick(loop, core, t+i*.1, x=500., found=False)
        assert 'patrol_rejoined' in kinds(loop)
        assert not loop.status()['sweep']['patrol_route']['returning']
        assert loop._anchor.state == 'hold'
        dispatched = len(loop.dispatched)
        tick(loop, core, t+8., found=False)
        assert loop.running and len(loop.dispatched) == dispatched and not loop.caster.holding
        for i in range(81, 86):
            frame(core, t+i*.1, mobs=[mob(7, x=550., pid=2)])
            loop.tick(t+i*.1)
        assert loop.fsm.stats.total_casts == 1
    finally:
        loop.stop_session()


@pytest.mark.parametrize('mode', ['anchor', 'single'])
def test_each_completed_return_gives_next_fall_a_fresh_budget(tmp_path, mode):
    loop, core = setup_return(tmp_path, mode)
    try:
        t = time.perf_counter()
        fall(loop, core, t)
        first_deadline = loop._patrol_return_deadline
        # Spend most of the first budget, then really land back at the target.
        for i in range(14, 451):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        finish(loop, True)
        for i in range(451, 461):
            tick(loop, core, t+i*.1)
        assert loop.running
        assert loop._patrol_return_deadline is None
        assert loop._patrol_returning_since is None
        fall(loop, core, t+50.)
        events = [e for e in loop.events if e['kind'] == 'patrol_off_route']
        assert len(events) == 2
        assert events[1]['budget_s'] == 60.
        assert loop._patrol_return_deadline == pytest.approx(events[1]['timestamp']+60.)
        assert loop._patrol_return_deadline > first_deadline
        # Total time across falls exceeds 60 seconds, but the second has time left.
        for i in range(514, 751):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        assert loop.running and loop._patrol_returning_since is not None
    finally:
        loop.stop_session()


def test_anchor_sweep_fall_aborts_lap_and_restarts_interval_after_return(tmp_path):
    loop, core = setup_return(tmp_path, anchor={'interval_s': 10})
    try:
        t = time.perf_counter()
        for i in range(5): tick(loop, core, t+i*.1)
        tick(loop, core, t+10.5)
        assert loop._anchor.state == 'sweep'
        for i in range(1, 10):
            tick(loop, core, t+10.5+i*.1, pid=1, x=50., found=False)
        assert loop.sweep.current == loop._anchor.plan.point
        assert 'anchor_sweep_aborted' in kinds(loop)
        assert loop._anchor.sweeps == 0 and loop._anchor.state == 'recenter'
        finish(loop, False, 'patrol_off_route')
        tick(loop, core, t+11.5, pid=1, x=50., found=False)
        finish(loop, True)
        for i in range(120, 126): tick(loop, core, t+i*.1, found=False)
        assert loop._anchor.state == 'hold'
        assert loop._anchor.next_sweep_at >= t+22.3
    finally:
        loop.stop_session()


@pytest.mark.parametrize('problem', ['stale', 'ambiguous', 'held', 'low_confidence', 'invalid', 'air', 'rope', 'vertical'])
def test_untrusted_or_ungrounded_pose_cannot_start_blind_return(tmp_path, problem):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        for i in range(1, 54):
            now=t+i*.1
            frame(core, now, pid=1, x=50.)
            core.snapshot['player']['found'] = False
            p=core.navigation_pose
            if problem == 'stale': p=replace(p, t=t-1)
            elif problem == 'ambiguous': p=replace(p, minimap=replace(p.minimap, ambiguous=True))
            elif problem == 'held': p=replace(p, minimap=replace(p.minimap, offset_from_hold=True))
            elif problem == 'low_confidence': p=replace(p, minimap=replace(p.minimap, confidence=.1))
            elif problem == 'invalid': p=replace(p, ok=False)
            elif problem == 'air': p=replace(p, platform_id=None)
            elif problem == 'rope': p=replace(p, rope_id=3)
            elif problem == 'vertical': p=replace(p, raw_y=i*10.)
            core.navigation_pose=p
            loop.tick(now)
        assert 'patrol_off_route' not in kinds(loop)
        assert not any(a.kind == 'navigate' for a, _ in loop.dispatched)
        if problem in ('air', 'rope', 'vertical'):
            assert loop.running  # Trusted localization is not lost with visual evidence.
        else:
            assert loop.stop_reason == 'perception_timeout'
    finally:
        loop.stop_session()


@pytest.mark.parametrize('failure', ['pose_lost', 'budget', 'no_path'])
def test_return_stops_and_releases_keys_on_navigation_failure(tmp_path, failure):
    loop, core = setup_return(tmp_path)
    try:
        t=time.perf_counter()
        if failure == 'no_path':
            core.motion.graph.edges[:] = [e for e in core.motion.graph.edges if e.source != 1]
        core.driver.active.add('right')
        fall(loop, core, t)
        if failure == 'pose_lost':
            tick(loop, core, t+1.4, pid=1, x=50., found=False, t=t-1)
        elif failure == 'budget':
            for i in range(14, 701):
                tick(loop, core, t+i*.1, pid=1, x=50., found=False)
                if not loop.running: break
        else:
            tick(loop, core, t+1.4, pid=1, x=50., found=False)
        assert not loop.running and loop.stop_reason.startswith('patrol_return')
        assert not core.driver.active
    finally:
        loop.stop_session()


def test_planned_transit_is_not_a_fall_when_player_is_occluded(tmp_path):
    edges=[Edge(1,3,1,'jump','right',(0,1000),(0,1000),1),
           Edge(2,1,2,'jump','right',(0,1000),(0,1000),1),
           Edge(3,2,3,'down_jump','down',(0,1000),(0,1000),1)]
    loop,core=setup_return(tmp_path,'single',graph=three_platforms(edges),start_pid=3)
    try:
        t=time.perf_counter()
        for i in range(1,20): tick(loop,core,t+i*.1,pid=1,found=False)
        assert 'patrol_off_route' not in kinds(loop)
    finally:
        loop.stop_session()


def test_timeout_event_preserves_failure_evidence(tmp_path):
    loop,core=setup_return(tmp_path, 'single')
    try:
        t=time.perf_counter();tick(loop,core,t)
        for i in range(1,54): tick(loop,core,t+i*.1,found=False)
        event=next(e for e in loop.events if e['kind']=='perception_timeout')
        assert event['player']['reason']=='name_and_medal_occluded'
        assert event['navigation_pose']['platform']==2
        assert event['pose_age_s'] < .01
        assert 'keys' in event
    finally:
        loop.stop_session()


def test_reacquisition_grace_is_finite_and_is_not_refreshed_by_minimap(tmp_path):
    loop, core = setup_return(tmp_path, 'single')
    try:
        t = time.perf_counter(); fall(loop, core, t)
        finish(loop, True)
        for i in range(14, 20): tick(loop, core, t+i*.1, found=False)
        assert 'patrol_return_complete' in kinds(loop)
        completed = next(e['timestamp'] for e in loop.events if e['kind'] == 'patrol_return_complete')
        for i in range(1, 50): tick(loop, core, completed+i*.1, found=False)
        assert loop.running
        tick(loop, core, completed+5.1, found=False)
        assert loop.stop_reason == 'perception_timeout' and not loop.running
    finally:
        loop.stop_session()


@pytest.mark.parametrize('state', ['hold', 'recenter', 'chase', 'sweep'])
@pytest.mark.parametrize('problem', ['occluded', 'deferred', 'stale', 'error'])
def test_anchor_all_phases_keep_session_with_trusted_navigation(tmp_path, state, problem):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        loop._last_valid = t
        loop._anchor.state = state
        for i in range(1, 101):
            now = t+i*.1
            # Outside stand tolerance: normal recentering must use the same policy.
            frame(core, now, x=450.)
            core.snapshot['player'].update(found=False, reason=problem)
            if problem == 'stale':
                core.snapshot.update(stale=True, timestamp=now-.7)
            if problem == 'error':
                core.snapshot['error'] = 'temporary capture failure'
            loop.tick(now)
        assert loop.running and loop._last_valid == t
        assert not loop.caster.holding
        assert not loop.dispatched
        assert 'player_occlusion_recovery' not in kinds(loop)
    finally:
        loop.stop_session()


@pytest.mark.parametrize('mode', ['full', 'single', 'multi'])
def test_patrol_modes_keep_visual_timeout(tmp_path, mode):
    if mode == 'full':
        from tests.test_combat_sweep import scene as full_scene
        loop, core = full_scene(tmp_path)
    else:
        route = route_obj((1, 2), mode='multi') if mode == 'multi' else route_obj()
        loop, core = scene(tmp_path, route=route)
    try:
        # Full-sweep fixtures use legacy perception settings; exercise production gating.
        loop.cfg['sweep']['require_player_evidence'] = True
        t = time.perf_counter()
        loop._last_valid = t
        frame(core, t+5.1)
        core.snapshot['player']['found'] = False
        assert loop._anchor is None
        loop.tick(t+5.1)
        assert not loop.running and loop.stop_reason == 'perception_timeout'
    finally:
        loop.stop_session()


def test_anchor_return_waits_for_composite_evidence_without_visual_deadline(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter(); fall(loop, core, t)
        finish(loop, True)
        for i in range(14, 150):
            tick(loop, core, t+i*.1, found=False)
        assert loop.running and loop._patrol_returning_since is None
        assert not loop.caster.holding
        assert 'player_occlusion_recovery' not in kinds(loop)
        # Feed the existing perception layer's composite stationary evidence.
        for i in range(150, 155):
            frame(core, t+i*.1, mobs=[mob(7, x=550., pid=2)])
            core.snapshot['player'].update(found=True, source='stationary')
            loop.tick(t+i*.1)
        assert loop.running and loop.fsm.stats.total_casts > 0
        assert loop._patrol_rejoined_at is None
    finally:
        loop.stop_session()


def test_anchor_long_recognition_loss_jumps_once_and_rearms_after_evidence(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        for i in range(300):
            tick(loop, core, t+i*.1, found=False)
        assert 'jump' not in core.driver.downs
        tick(loop, core, t+30., found=False)
        assert core.driver.downs.count('jump') == 1
        assert 'jump' not in core.driver.active
        for i in range(301, 701):
            tick(loop, core, t+i*.1, found=False)
        assert loop.running and core.driver.downs.count('jump') == 1
        assert loop.fsm.stats.total_casts == 0
        tick(loop, core, t+70.1, found=True)
        for i in range(702, 1004):
            tick(loop, core, t+i*.1, found=False)
        assert core.driver.downs.count('jump') == 2
        assert kinds(loop).count('anchor_recognition_jump') == 2
        assert not loop.dispatched
    finally:
        loop.stop_session()


@pytest.mark.parametrize('blocked', ['moving', 'air', 'rope', 'untrusted', 'returning', 'patrol'])
def test_recognition_jump_requires_idle_trusted_grounded_anchor(tmp_path, blocked):
    loop, core = setup_return(tmp_path, 'single' if blocked == 'patrol' else 'anchor')
    try:
        t = time.perf_counter()
        for i in range(5): tick(loop, core, t+i*.1, found=False)
        navigation = loop._patrol_navigation_view(t+.4)
        loop._anchor_jump_since = t-31
        if blocked == 'moving': core.driver.active.add('left')
        if blocked == 'air': navigation['pose']['grounded'] = False
        if blocked == 'rope': navigation['pose']['rope'] = 5
        if blocked == 'untrusted': navigation = None
        if blocked == 'returning': loop._patrol_returning_since = t
        loop._anchor_recovery_jump(navigation, t+.4)
        assert 'jump' not in core.driver.downs
    finally:
        loop.stop_session()


def test_recognition_jump_clock_freezes_during_pause(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        for i in range(101): tick(loop, core, t+i*.1, found=False)
        loop.pause('focus_lost')
        loop._paused_at = t+10.
        assert loop.resume(t+110.)
        for i in range(1101, 1300): tick(loop, core, t+i*.1, found=False)
        assert 'jump' not in core.driver.downs
        tick(loop, core, t+130., found=False)
        assert core.driver.downs.count('jump') == 1
    finally:
        loop.stop_session()


def test_anchor_return_wait_does_not_hide_lost_navigation(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter(); fall(loop, core, t)
        finish(loop, True)
        for i in range(14, 90):
            tick(loop, core, t+i*.1, found=False)
        assert loop.running
        tick(loop, core, t+9., found=False, ok=False)
        assert not loop.running and loop.stop_reason == 'perception_timeout'
    finally:
        loop.stop_session()


def test_pausing_return_preserves_remaining_budget_and_resumes_navigation(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter(); fall(loop, core, t)
        loop.pause('lie_detector_pause')
        loop._paused_at = t+1.3
        finish(loop, False, 'lie_detector_pause')
        loop.tick(t+1.4)
        assert loop.resume(t+21.3)
        for i in range(214, 270):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        assert loop.running
        assert loop.dispatched[-1][0].kind == 'navigate'
        for i in range(270, 901):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
            if not loop.running: break
        assert loop.stop_reason == 'patrol_return_failed'
    finally:
        loop.stop_session()


def test_repeated_frozen_minimap_frame_does_not_confirm_landing(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t=time.perf_counter(); tick(loop,core,t)
        for i in range(1,12):
            tick(loop,core,t+i*.1,pid=1,x=50.,found=False,t=t+.1)
        assert 'patrol_off_route' not in kinds(loop)
    finally:
        loop.stop_session()


def test_navigation_pose_sampled_after_tick_start_is_not_mistaken_for_future_data(tmp_path, monkeypatch):
    loop, core = setup_return(tmp_path)
    try:
        t=time.perf_counter(); fall(loop,core,t)
        # A new M3 frame arrives while gate/worker bookkeeping is running.
        monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: t+1.42)
        tick(loop,core,t+1.4,pid=1,x=50.,found=False,t=t+1.41)
        assert loop.running
    finally:
        loop.stop_session()


def test_anchor_return_walk_uses_selected_platform_bounds_on_overlapping_surface(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        core.motion.graph.platforms[3] = Platform(3, [Foothold(3,0,0,0,200,400,200,0,0)])
        t=time.perf_counter(); fall(loop,core,t)
        finish(loop, True)
        for i in range(14,20): tick(loop,core,t+i*.1,pid=3,x=300.,found=False,raw_y=160.,feet_y=200.)
        action, _ = loop.dispatched[-1]
        # P3 overlaps P2 at the current x but ends before anchor x=500.
        assert action.kind == 'walk' and action.platform_id == 2 and action.x == 500.
    finally:
        loop.stop_session()


def test_real_return_worker_navigates_then_leaves_recenter_to_next_tick(tmp_path):
    loop, core = setup_return(tmp_path)
    calls=[]
    core.motion.walk_to_x = lambda x, **kwargs: calls.append((x,kwargs)) or True
    try:
        # The in-memory core replaces OS input; run the production worker dispatcher.
        submit = CombatLoop._submit.__get__(loop)
        submit(CombatAction('navigate',2,500.,timeout_s=8.),'patrol_return',time.perf_counter())
        loop.worker.join(2)
        assert not loop.worker.is_alive() and loop._result['ok']
        assert calls == []  # Do not blindly walk before a fresh landing confirmation.
        loop._poll_worker(time.perf_counter())
        submit(CombatAction('walk',2,500.,timeout_s=3.),'patrol_return',time.perf_counter())
        loop.worker.join(2)
        assert not loop.worker.is_alive() and loop._result['ok']
        assert calls[0][0] == 500. and calls[0][1]['bounds'] == (0,1000)
        assert not core.driver.active
    finally:
        loop.stop_session()
