"""HP 失读只报告unknown，不打断玩家授权的巡逻或攻击。"""
import pytest

from tests.test_combat import mob
from tests.test_combat_integration import loop
from tests.test_combat_sweep import scene, frame


@pytest.mark.parametrize('strategy', ['dynamic', 'sweep'])
@pytest.mark.parametrize('elapsed', [5., 30.])
def test_hp_unknown_does_not_stop_fresh_patrol(tmp_path, strategy, elapsed):
    if strategy == 'sweep':
        combat, core = scene(tmp_path)
    else:
        combat, core = loop(tmp_path)
        combat.start_session(True)
    combat.hp_reader = lambda: None
    try:
        now = combat._session_started+elapsed
        frame(core, now)
        combat.tick(now)
        status = combat.status()
        assert status['running'] and status['hp_state'] == 'unknown'
        assert status['stop_reason'] == ''
    finally:
        combat.stop_session()


def test_hp_unknown_does_not_block_sweep_attack_while_walking(tmp_path):
    combat, core = scene(tmp_path)
    combat.hp_reader = lambda: None
    try:
        now = combat._session_started
        frame(core, now)
        combat.tick(now)
        core.driver.active.add('right')
        frame(core, now+6., mobs=[mob()])
        combat.tick(now+6.)
        status = combat.status()
        assert status['running'] and status['hp_state'] == 'unknown'
        assert status['sweep']['walking_casts'] == 1
        assert not combat._action_cancel.is_set()
    finally:
        combat.stop_session()


def test_hp_unknown_keeps_perception_timeout(tmp_path):
    combat, core = loop(tmp_path)
    combat.hp_reader = lambda: None
    combat.start_session(True)
    try:
        now = combat._session_started
        frame(core, now)
        combat.tick(now)
        core.snapshot['stale'] = True
        combat.tick(now+5.)
        assert not combat.running
        assert combat.stop_reason == 'perception_timeout'
    finally:
        combat.stop_session()
