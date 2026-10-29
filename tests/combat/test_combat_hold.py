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
        # A walk completion must not release a concurrently held attack.
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        loop.worker.join(2)
        assert core.driver.active == {'attack'}
        loop._poll_worker(time.perf_counter())
        loop._submit(CombatAction('navigate', 2, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert 'attack' not in core.driver.active
        loop.worker.join(2)
    finally:
        loop.stop_session()
