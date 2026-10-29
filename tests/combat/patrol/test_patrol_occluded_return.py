"""掉落回归与遮挡：旧的自派回归、预算与"长期失识别跳一次"逻辑已全部删除。

新契约（06B §9.3、§9.4、§9.6）：掉落只提交 ``off_route`` 线索，回归动作由统一脱困负责；
视觉丢失不再停止会话，也不为了让人物露出来而移动或跳跃。
"""
from dataclasses import replace
import time

import pytest

from src.combat.grounding import GroundMonitor
from src.combat.loop import CombatLoop
from src.combat.models import CombatAction
from tests.combat.patrol.test_anchor_patrol import anchor_scene
from tests.combat.patrol.test_patrol_route_loop import frame, finish, kinds, scene, route_obj, three_platforms
from src.topology.model import Edge, Foothold, Platform


def setup_return(tmp_path, mode='anchor', **kwargs):
    loop, core = (anchor_scene(tmp_path, **kwargs) if mode == 'anchor' else scene(tmp_path, **kwargs))
    loop.ground = GroundMonitor(loop.cfg)
    loop._grounded = lambda: loop.ground.update(core.navigation_pose, core.snapshot['timestamp'])
    return loop, core


def tick(loop, core, now, *, pid=2, x=500., found=True, **changes):
    frame(core, now, pid=pid, x=x)
    core.snapshot['self'] = {'position': 'visual' if found else 'unusable', 'seen': found,
                             'reason': '' if found else 'no_strong_evidence'}
    if changes:
        core.navigation_pose = replace(core.navigation_pose, **changes)
    loop.tick(now)


def fall(loop, core, t):
    for i in range(5):
        tick(loop, core, t+i*.1)
    for i in range(1, 9):
        tick(loop, core, t+.4+i*.1, pid=1, x=50., found=False)
    if loop.worker and loop._cancel_reason == 'patrol_off_route':
        finish(loop, False, 'patrol_off_route')
        tick(loop, core, t+1.3, pid=1, x=50., found=False)
    return t+1.3


@pytest.mark.parametrize('mode', ['anchor', 'single'])
def test_fall_reports_clue_and_survives_long_occlusion(tmp_path, mode):
    loop, core = setup_return(tmp_path, mode)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        fall(loop, core, t)
        assert 'patrol_off_route' in kinds(loop)
        assert [clue.kind for clue in clues] == ['off_route']
        assert clues[0].detail['target']['platform_id'] in (1, 2)
        assert not any(a.kind == 'navigate' and owner == 'patrol_return'
                       for a, owner in loop.dispatched)
        for i in range(14, 302):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        assert loop.running and not loop.caster.holding
        assert loop.fsm.stats.total_casts == 0
    finally:
        loop.stop_session()


@pytest.mark.parametrize('state', ['hold', 'recenter', 'chase', 'sweep'])
@pytest.mark.parametrize('problem', ['occluded', 'deferred', 'stale', 'error'])
def test_anchor_all_phases_keep_session_with_trusted_navigation(tmp_path, state, problem):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        loop._anchor.state = state
        for i in range(1, 101):
            now = t+i*.1
            # Outside stand tolerance: normal recentering must use the same policy.
            frame(core, now, x=450.)
            core.snapshot['self'].update(position='unusable', seen=False,
                                         reason='' if problem == 'occluded' else problem)
            if problem == 'stale':
                core.snapshot.update(stale=True, timestamp=now-.7)
            if problem == 'error':
                core.snapshot['error'] = 'temporary capture failure'
            loop.tick(now)
        assert loop.running and not loop.stop_reason
        assert not loop.caster.holding
        assert 'player_occlusion_recovery' not in kinds(loop)
        assert not any(owner == 'recovery' for _, owner in loop.dispatched)
    finally:
        loop.stop_session()


@pytest.mark.parametrize('problem', ['stale', 'ambiguous', 'held', 'low_confidence', 'invalid',
                                     'air', 'rope', 'vertical'])
def test_untrusted_or_ungrounded_pose_cannot_report_fall(tmp_path, problem):
    """定位不可信/未落地时不得提交掉落线索，更不得盲动。"""
    loop, core = setup_return(tmp_path)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        for i in range(1, 54):
            now=t+i*.1
            frame(core, now, pid=1, x=50.)
            core.snapshot['self'].update(position='unusable', seen=False)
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
        assert 'patrol_off_route' not in kinds(loop) and not clues
        assert loop.running and not loop.stop_reason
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


def test_anchor_sweep_fall_aborts_lap_and_returns_to_anchor_point(tmp_path):
    loop, core = setup_return(tmp_path, anchor={'interval_s': 10})
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        for i in range(5): tick(loop, core, t+i*.1)
        tick(loop, core, t+10.5)
        assert loop._anchor.state == 'sweep'
        for i in range(1, 10):
            tick(loop, core, t+10.5+i*.1, pid=1, x=50., found=False)
        assert loop.sweep.current == loop._anchor.plan.point
        assert 'anchor_sweep_aborted' in kinds(loop)
        assert loop._anchor.sweeps == 0
        assert [clue.kind for clue in clues] == ['off_route']
    finally:
        loop.stop_session()


def test_patrol_modes_keep_running_without_player_evidence(tmp_path):
    """三种巡逻模式都不再因为"看不到自己"而停止：valid 只看帧新鲜度与定位（06B §9.3）。"""
    for mode in ('full', 'single', 'multi'):
        if mode == 'full':
            from tests.combat.test_combat_sweep import scene as full_scene
            loop, core = full_scene(tmp_path)
        else:
            route = route_obj((1, 2), mode='multi') if mode == 'multi' else route_obj()
            loop, core = scene(tmp_path, route=route)
        try:
            t = time.perf_counter()
            frame(core, t+5.1)
            core.snapshot['self'].update(position='unusable', seen=False)
            assert loop._anchor is None
            loop.tick(t+5.1)
            assert loop.running and not loop.stop_reason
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


def test_pause_freezes_recovery_and_keeps_session_alive(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        fall(loop, core, t)
        assert loop.pause('lie_detector_pause')
        before = loop.recovery.status()
        for i in range(14, 40):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
            assert loop.recovery.next_command(t+i*.1) is None      # 冻结期间不出指令
        assert loop.running and loop.paused == 'lie_detector_pause'
        # 测谎时间不计入脱困预算
        assert loop.recovery.status().elapsed_s == before.elapsed_s
        assert loop.resume(t+21.3)
        for i in range(214, 270):
            tick(loop, core, t+i*.1, pid=1, x=50., found=False)
        assert loop.running and not loop.stop_reason
    finally:
        loop.stop_session()


def test_unstuck_worker_navigates_then_leaves_recenter_to_next_tick(tmp_path):
    """脱困 owner 的 navigate 仍走原导航路径，落地确认后才交给下一次 tick 走位。"""
    loop, core = setup_return(tmp_path)
    calls=[]
    core.motion.walk_to_x = lambda x, **kwargs: calls.append((x,kwargs)) or True
    try:
        submit = CombatLoop._submit.__get__(loop)
        submit(CombatAction('navigate',2,500.,timeout_s=8.),'unstuck',time.perf_counter())
        loop.worker.join(2)
        assert not loop.worker.is_alive() and loop._result['ok']
        assert calls == []  # Do not blindly walk before a fresh landing confirmation.
        loop._poll_worker(time.perf_counter())
        submit(CombatAction('walk',2,500.,timeout_s=3.),'unstuck',time.perf_counter())
        loop.worker.join(2)
        assert not loop.worker.is_alive() and loop._result['ok']
        assert calls[0][0] == 500. and calls[0][1]['bounds'] == (0,1000)
        assert not core.driver.active
    finally:
        loop.stop_session()
