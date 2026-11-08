"""Hold input lifecycle; no live game input or assumed repeated spell count."""
import time

import pytest

from src.combat.cast import CastController
from src.combat.models import CombatAction
from src.common.config import load_config
from tests.combat.test_combat import Driver, mob, perception
from tests.combat.test_combat_sweep import scene, frame
from tests.combat.test_combat_integration import sweep_loop


def test_one_keydown_across_ticks_and_target_id_changes():
    driver = Driver()
    caster = CastController(driver, load_config(), wait=lambda _: pytest.fail('hold must not sleep'))
    assert caster.cast(perception([mob()]))['ok']
    for i in range(2, 20):
        p = perception([mob(i)])
        caster.maintain(p)
        assert not caster.cast(p)['ok']
        assert driver.active == {'attack'}
    assert driver.downs == ['attack']
    caster.maintain(perception([mob(action='die1')]))
    assert not driver.active
    assert caster.cast(perception([mob(20)]))['ok']  # No estimated cooldown after release.


@pytest.mark.parametrize('reason', ['empty', 'stale', 'airborne', 'rope', 'outside', 'error'])
def test_hold_releases_on_invalid_target_or_pose(reason):
    driver = Driver()
    caster = CastController(driver, load_config())
    p = perception([mob()])
    assert caster.cast(p)['ok']
    if reason == 'empty': p['mobs'] = []
    if reason == 'stale': p['stale'] = True
    if reason == 'airborne': p['pose']['grounded'] = False
    if reason == 'rope': p['pose']['rope'] = 1
    if reason == 'outside': p['mobs'][0]['in_range'] = False
    if reason == 'error': p['error'] = 'detector failed'
    caster.maintain(p)
    assert not driver.active


@pytest.mark.parametrize('block', ['empty', 'stale', 'airborne', 'focus', 'pause', 'stop'])
def test_sweep_loop_releases_held_key(tmp_path, block):
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    t = time.perf_counter()
    frame(core, t, [mob()])
    loop.tick(t)
    assert core.driver.active == {'attack'}
    frame(core, t+.2, [] if block == 'empty' else [mob()])
    if block == 'stale': core.snapshot['stale'] = True
    if block == 'airborne': core.snapshot['pose']['grounded'] = False
    if block == 'focus': core.foreground = False
    if block == 'pause': loop.pause('test')
    if block == 'stop': loop.stop_session()
    loop.tick(t+.2)
    assert 'attack' not in core.driver.active
    loop.stop_session()


def test_worker_completion_preserves_hold_and_navigation_releases(tmp_path, monkeypatch):
    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', lambda *a, **kw: True)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    loop.caster.ground_guard = lambda: True   # 本测试只关心动作收尾不松开按住的攻击键
    core.snapshot = perception([mob()], ts=time.perf_counter())
    try:
        # 全地图巡逻在决策线程直接施法；按住模式下攻击键保持按下。
        assert loop.caster.cast(core.snapshot)['ok']
        assert core.driver.active == {'attack'} and loop.caster.holding
        # 11-08 按手动习惯：起步前先松开技能键（不再按着技能走）。
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert 'attack' not in core.driver.active and not loop.caster.holding
        loop.worker.join(2)
        loop._poll_worker(time.perf_counter())
        assert loop.caster.cast(core.snapshot)['ok'] and core.driver.active == {'attack'}
        loop._submit(CombatAction('navigate', 2, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert 'attack' not in core.driver.active
        loop.worker.join(2)
    finally:
        loop.stop_session()


def test_release_waits_for_the_current_cast_animation():
    class Recorder(Driver):
        def __init__(self):
            super().__init__()
            self.until = []

        def hold_movement_until(self, t):
            self.until.append(t)

    driver, now = Recorder(), [10.0]
    cfg = load_config()
    cfg['combat']['cast_recovery_ms'] = 500
    caster = CastController(driver, cfg, clock=lambda: now[0])
    assert caster.cast(perception([mob()]))['ok']
    now[0] = 11.2                          # 按住 1.2s：第 3 次动作从 11.0 开始，做到 11.5
    caster.release()
    assert driver.until == [pytest.approx(11.5)]


def test_walk_cast_stop_keeps_skill_held_and_releases_direction(tmp_path, monkeypatch):
    import threading
    from src.motion.controller import MotionAborted
    started = threading.Event()

    def walk(motion, *a, **kw):
        core.driver.key_down("left")
        started.set()
        while not loop._action_cancel.is_set():
            time.sleep(.005)
        core.driver.key_up("left")
        raise MotionAborted('急停')

    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', walk)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    loop.caster.ground_guard = lambda: True
    core.motion.walk_to_x = lambda *a, **kw: walk(core.motion)
    core.snapshot = perception([mob()], ts=time.perf_counter())
    try:
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert started.wait(2), loop._result
        assert loop.caster.cast(core.snapshot)['ok']        # 走着按住技能
        loop._cancel_action('sweep_attack')                 # 停步
        loop.worker.join(2)
        assert core.driver.active == {'attack'} and loop.caster.holding
    finally:
        loop.stop_session()


def test_finished_action_wakes_the_decision_loop(tmp_path, monkeypatch):
    """11-09：行走一结束就叫醒决策线程，先松再按时不用等满 0.2s 基础节拍才出手。"""
    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', lambda *a, **kw: True)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    core.motion.walk_to_x = lambda *a, **kw: True
    woken = []
    loop.wake = lambda: woken.append(time.perf_counter())
    try:
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        loop.worker.join(2)
        assert woken
    finally:
        loop.stop_session()
