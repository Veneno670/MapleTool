"""06B §10 集成测试 #13–#19：真实 CombatLoop.tick + 统一脱困，假 core / driver / motion。"""

import re
import time
from pathlib import Path

import pytest

from src.combat.models import CombatAction
from src.recovery.contract import Clue
from tests.combat.patrol.test_patrol_occluded_return import fall, setup_return, tick
from tests.combat.patrol.test_patrol_route_loop import finish, frame, kinds, route_obj

ROOT = Path(__file__).resolve().parents[2]


def run(loop, core, t0, seconds, dt=.2, **kw):
    t = t0
    for _ in range(int(round(seconds/dt))):
        t += dt
        tick(loop, core, t, **kw)
        if not loop.running:
            break
    return t


def complete_unstuck(loop, ok=True):
    """把脱困动作线程的结果交回（假动作线程）；接管时被取消的原任务动作也在这里结束。"""
    if loop.worker is not None and loop._cancel_reason == 'recovery_takeover':
        finish(loop, False, 'recovery_takeover')
        return False
    if loop.worker is not None and loop._owner == 'unstuck':
        finish(loop, ok, '' if ok else 'motion_failed')
        return True
    return False


# ---- #13 旧停止入口都不再停止 ----

def test_frame_stale_does_not_stop(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        for k in range(1, 40):
            frame(core, t, pid=2, x=500.)      # 快照时间不前进 → 断流
            loop.tick(t+k*.2)
        assert loop.running and not loop.stop_reason
        assert loop.status()['recovery']['state'] == 'active'
        assert loop.status()['recovery']['primary'] == 'frame_stale'
    finally:
        loop.stop_session()


def test_no_progress_does_not_stop(tmp_path):
    loop, core = setup_return(tmp_path, mode='single')
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        loop.worker = None
        loop._submit(CombatAction('navigate', 1, 100., timeout_s=1e9), 'sweep', t)
        loop._action_timeout = 1e9
        t = run(loop, core, t, 31.)
        assert loop.running and not loop.stop_reason
        assert loop.status()['recovery']['state'] == 'active'
        assert 'no_progress' in loop.status()['recovery']['clues']
    finally:
        loop.stop_session()


def test_sweep_navigation_failures_do_not_stop(tmp_path):
    # 单平台已改为守站点（MOB_CHASE §4.11），用多平台路线制造扫荡导航失败
    loop, core = setup_return(tmp_path, mode='single', route=route_obj((1, 2), 'multi'))
    try:
        t = time.perf_counter()
        for k in range(12):
            tick(loop, core, t+k*.2)
            if loop.worker is not None and loop._owner == 'sweep':
                loop._sweep_kind = 'navigate'
                finish(loop, False, 'P2 到 P1 无路径')
        assert loop.running and not loop.stop_reason
        assert loop.status()['recovery']['state'] == 'active'
        assert 'navigation_failed' in loop.status()['recovery']['clues']
    finally:
        loop.stop_session()


def test_unexpected_rope_does_not_stop(tmp_path):
    loop, core = setup_return(tmp_path, mode='single')
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        loop.worker = None
        t = run(loop, core, t, 4., pid=None, rope_id=5, platform_id=None)
        assert loop.running and not loop.stop_reason
        assert loop.status()['recovery']['primary'] == 'unexpected_rope'
    finally:
        loop.stop_session()


# ---- #14 接管 ----

def test_takeover_cancels_releases_and_blocks_the_original_task(tmp_path):
    loop, core = setup_return(tmp_path)
    released = []
    loop.caster.release = lambda *a: released.append(1)
    try:
        t = time.perf_counter()
        tick(loop, core, t)
        loop.worker = None
        loop._submit(CombatAction('walk', 2, 900., timeout_s=1e9), 'sweep', t)
        core.driver.active.update({'right', 'attack'})
        loop.recovery.report(Clue('navigation_failed', t, {'platform_id': 2, 'x': 500.}))
        tick(loop, core, t+.1)
        assert loop.recovery.state == 'active'
        assert loop._cancel_reason == 'recovery_takeover' and loop._action_cancel.is_set()
        assert not core.driver.active and released
        before = list(loop.dispatched)
        finish(loop, False, 'recovery_takeover')
        for k in range(2, 6):
            tick(loop, core, t+k*.1)
        # 接管期间原任务不派发：只可能出现 owner == 'unstuck'
        assert all(owner == 'unstuck' for _, owner in loop.dispatched[len(before):])
    finally:
        loop.stop_session()


# ---- #15 掉落回归成功 ----

def test_off_route_recovery_returns_and_finishes_the_anchor_return(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        t = fall(loop, core, t)
        assert loop.recovery.state == 'active' and loop.recovery.primary == 'off_route'
        # 第 0 级核实后第 1 级：导航回定点
        for k in range(1, 8):
            complete_unstuck(loop) if loop._owner != 'unstuck' else None
            tick(loop, core, t+k*.1, pid=1, x=50., found=False)
            if loop.worker is not None and loop._owner == 'unstuck':
                break
        action, owner = loop.dispatched[-1]
        assert owner == 'unstuck' and action.kind == 'navigate' and action.platform_id == 2
        complete_unstuck(loop, True)
        t = t+.8
        t = run(loop, core, t, 3.)        # 回到定点平台，落地并持续 2 s
        assert loop.recovery.state == 'idle'
        assert 'recovery_succeeded' in kinds(loop) and 'patrol_return_complete' in kinds(loop)
        assert loop._anchor.state != 'returning'
        assert loop.running
    finally:
        loop.stop_session()


# ---- #16 全部失败 → recovery_failed ----

def test_all_levels_failing_stops_with_recovery_failed(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        t = fall(loop, core, t)
        for k in range(1, 3000):
            tick(loop, core, t+k*.1, pid=1, x=50., found=False)
            complete_unstuck(loop, True)          # 动作“成功”，人却始终在路线外
            if not loop.running:
                break
        assert not loop.running and loop.stop_reason == 'recovery_failed'
        failed = next(e for e in loop.events if e.get('kind') == 'recovery_failed')
        assert failed['steps'] and failed['failure']
    finally:
        loop.stop_session()


# ---- #17 外部优先 ----

def test_user_stop_and_lie_detector_take_precedence(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        t = fall(loop, core, t)
        assert loop.recovery.state == 'active'
        assert loop.pause('lie_detector_pause')
        elapsed = loop.recovery.status().elapsed_s
        downs = len(core.driver.downs)
        for k in range(1, 50):
            tick(loop, core, t+k*.1, pid=1, x=50., found=False)
        assert loop.recovery.status().elapsed_s == elapsed and len(core.driver.downs) == downs
        assert loop.resume(t+5.)
        loop.stop_session('user_stop')
        assert loop.stop_reason == 'user_stop' and loop.recovery.state == 'idle'
    finally:
        loop.stop_session()


# ---- #18 停止入口白名单（静态检查） ----

def test_old_stop_reasons_are_gone_from_the_loop():
    # CombatLoop 的方法分布在 loop.py 与 control/ 的各组件里，白名单要覆盖全部。
    files = [ROOT/'src/combat/loop.py', *sorted((ROOT/'src/combat/control').glob('*.py'))]
    source = '\n'.join(path.read_text(encoding='utf-8') for path in files)
    assert 'def stop_session' in source and 'def _check_gate' in source
    for old in ('perception_timeout', 'possible_stuck', 'sweep_navigation_failed', 'sweep_no_path',
                'patrol_return_failed', 'rope_recovery_'):
        assert old not in source, old
    calls = re.findall(r"stop_session\(([^)]*)\)", source)
    allowed = ("'start_cancelled'", "'auto_resume_cancelled'", "'external_stop_or_focus_lost'",
               "self.patrol.stop_reason", "decision.reason",
               "f'combat_error: {exc}'", "'core_shutdown'", "'recovery_failed'", "self, reason='user_stop', emergency=False")
    assert all(c in allowed for c in calls), calls


# ---- #19 tracking_context ----

def test_tracking_context_modes(tmp_path):
    loop, core = setup_return(tmp_path)
    try:
        t = time.perf_counter()
        for k in range(3):
            tick(loop, core, t+k*.1)
        ctx = loop.tracking_context()
        assert ctx.mode == 'stationary' and ctx.anchor[0] == 2
        loop.pause('lie_detector_pause')
        assert loop.tracking_context().mode == 'paused'
        loop.resume(t+1.)
        fall(loop, core, t+1.)
        assert loop.recovery.state == 'active' and loop.tracking_context().mode == 'recovering'
        session = loop.tracking_context().session
        loop.stop_session()
        assert loop.tracking_context().mode == 'idle' and loop.tracking_context().session != session
    finally:
        loop.stop_session()
    loop, core = setup_return(tmp_path/'p', mode='single', route=route_obj((1, 2), 'multi'))
    try:
        tick(loop, core, time.perf_counter())
        assert loop.tracking_context().mode == 'patrol'
    finally:
        loop.stop_session()
