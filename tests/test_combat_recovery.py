"""感知遮挡恢复只用新鲜 M3 定位；失效感知始终禁止施法。"""
from types import SimpleNamespace
from tests.test_combat import perception
from tests.test_combat_integration import TestCore
from src.combat.loop import CombatLoop


def recovery_loop(tmp_path, x=100., platform=1, rope=None, pose_t=1.2):
    core = TestCore(tmp_path)
    core.motion.get_pose = lambda: SimpleNamespace(ok=True, t=pose_t, x=x, feet_y=100.,
                                                   raw_y=60., platform_id=platform, rope_id=rope)
    calls = []
    core.motion.walk_to_x = lambda x, **k: calls.append((x, k)) or True
    loop = CombatLoop(core, core.map_doc, hp_reader=lambda: (1344, 1344))
    loop.start_session(True)
    loop._last_valid = loop._hp_valid = 0.
    loop.ground.update(SimpleNamespace(ok=True, t=.8, x=x, feet_y=100., raw_y=60.,
                                      platform_id=platform, rope_id=rope), .8)
    core.snapshot = perception([], ts=1.2)
    core.snapshot['stale'] = True
    core.snapshot['player'] = {'found': False, 'reason': 'no consistent player evidence'}
    return loop, core, calls


def test_occluded_idle_player_moves_once_using_fresh_m3_pose(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    try:
        loop.tick(1.2)
        assert loop.worker is not None
        loop.worker.join(1.)
        assert calls[0][0] == 220.
        assert calls[0][1]['timeout'] <= 3.6
        assert core.driver.downs == []
        loop._poll_worker(1.4)
        loop.tick(1.4)
        assert len(calls) == 1 and loop._last_valid == 0.
        assert loop.patrol._failures == 0
    finally:
        loop.stop_session()


def test_recovery_does_not_extend_original_five_second_watchdog(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    try:
        loop.tick(1.2); loop.worker.join(1.)
        loop.tick(5.)
        assert not loop.running and loop.stop_reason == 'perception_timeout'
        assert core.driver.downs == [] and len(calls) == 1
    finally:
        loop.stop_session()


def test_occlusion_recovery_chooses_side_with_safe_space(tmp_path):
    loop, core, calls = recovery_loop(tmp_path, x=975.)
    try:
        loop.tick(1.2); loop.worker.join(1.)
        assert calls[0][0] == 855.
    finally:
        loop.stop_session()


def test_stale_rope_and_unknown_platform_do_not_start_recovery(tmp_path):
    for kwargs in ({'pose_t': .1}, {'rope': 1}, {'platform': None}, {'platform': 999}):
        loop, core, calls = recovery_loop(tmp_path, **kwargs)
        try:
            loop.tick(1.2)
            assert loop.worker is None and not calls and not core.driver.downs
            assert loop.running
        finally:
            loop.stop_session()


def test_valid_player_and_short_outage_do_not_start_recovery(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    try:
        loop.tick(.8)
        assert loop.worker is None and not calls
        core.snapshot['stale'] = False
        loop.tick(1.2)
        assert not calls
    finally:
        loop.stop_session()


def test_recovery_requires_player_evidence_failure_not_generic_staleness(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    core.snapshot['player'] = {'found': True}
    try:
        loop.tick(1.2)
        assert loop.worker is None and not calls
    finally:
        loop.stop_session()


def test_unconfirmed_landing_does_not_start_recovery(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    loop.ground._signature = None
    try:
        loop.tick(1.2)
        assert loop.worker is None and not calls
    finally:
        loop.stop_session()


def test_recovery_cancels_on_platform_change_even_when_perception_stays_invalid(tmp_path):
    import threading
    loop, core, calls = recovery_loop(tmp_path)
    entered = threading.Event()
    def walking(*a, **k):
        entered.set(); loop._action_cancel.wait(1.)
        return False
    core.motion.walk_to_x = walking
    try:
        loop.tick(1.2); assert entered.wait(1.)
        core.motion.get_pose = lambda: SimpleNamespace(ok=True, t=1.4, platform_id=2, rope_id=None)
        loop._get_pose = core.motion.get_pose
        loop.tick(1.4)
        assert loop._action_cancel.is_set()
        loop.worker.join(1.)
    finally:
        loop.stop_session()
