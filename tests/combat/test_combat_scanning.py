"""宽平台扫描的合成回放，包含清完时限和动作回收；不发送真实按键。"""
from src.combat.loop import CombatLoop
from tests.combat.test_combat import perception, mob
from tests.combat.test_combat_integration import TestCore


def wide_loop(tmp_path):
    core = TestCore(tmp_path)
    core.map_doc = {'life': [dict(type='m', x=x, cy=100, fh=1) for x in (100, 900)]}
    calls = []
    core.motion.walk_to_x = lambda x, **kw: calls.append((x, kw)) or True
    core.snapshot = perception([], ts=10.)
    loop = CombatLoop(core, core.map_doc)
    loop.start_session(True)
    return loop, core, calls


def test_empty_wide_platform_scans_instead_of_waiting_stationary(tmp_path):
    loop, core, calls = wide_loop(tmp_path)
    try:
        loop.tick(10.)
        assert loop.worker is not None
        loop.worker.join(1.)
        assert calls and calls[0][0] == 420
        assert calls[0][1]['timeout'] <= 4.8
        assert loop.patrol.last_fresh == 10.
    finally:
        loop.stop_session()


def test_scan_failure_does_not_reset_clear_timer_or_skip_platform(tmp_path):
    loop, core, _ = wide_loop(tmp_path)
    core.motion.walk_to_x = lambda *a, **k: False
    try:
        loop.tick(10.)
        loop.worker.join(1.)
        loop._poll_worker(10.2)
        assert loop.patrol.last_fresh == 10.
        assert loop.patrol._failures == 0 and not loop.patrol.skipped
        loop.patrol.update(core.snapshot, 15.)
        assert loop.patrol.state.value == 'move_next'
    finally:
        loop.stop_session()


def test_scan_cannot_start_when_landing_is_unconfirmed(tmp_path):
    loop, core, calls = wide_loop(tmp_path)
    core.snapshot['pose']['grounded'] = False
    try:
        loop.tick(10.)
        assert loop.worker is None and not calls
    finally:
        loop.stop_session()


def test_scan_does_not_delay_attack_or_replace_target_approach(tmp_path):
    loop, core, calls = wide_loop(tmp_path)
    core.snapshot = perception([mob()], ts=10.)
    try:
        loop.tick(10.)
        loop.worker.join(1.)
        assert loop._owner == 'combat' and core.driver.downs == ['attack']
        assert not calls
    finally:
        loop.stop_session()


def test_scanner_uses_remaining_five_second_budget_and_preserves_route():
    from src.combat.scanning import PlatformScanner
    from src.combat.patrol.dynamic import PlatformPatrolFSM, PatrolPoint
    from tests.combat.test_combat import graph
    from src.common.config import load_config
    cfg = load_config(); g = graph()
    doc = {'life': [dict(type='m', x=x, cy=100, fh=1) for x in (100, 900)]}
    route = [PatrolPoint(1, 500, 2), PatrolPoint(2, 500, 1)]
    patrol = PlatformPatrolFSM(route, cfg, g)
    patrol.update(perception([], x=500), 10.)
    scanner = PlatformScanner(doc, g, cfg)
    action = scanner.next_action(perception([], x=500), patrol, 12.)
    assert action.kind == 'walk' and action.platform_id == 1 and action.x == 180
    assert abs(action.timeout_s-2.8) < 1e-8
    assert scanner.next_action(perception([], x=500), patrol, 14.8) is None
    assert patrol.route == route and patrol.last_fresh == 10.


def test_narrow_or_live_or_different_platform_is_not_scanned():
    from src.combat.scanning import PlatformScanner
    from src.combat.patrol.dynamic import PlatformPatrolFSM, PatrolPoint
    from tests.combat.test_combat import graph
    from src.common.config import load_config
    cfg = load_config(); g = graph()
    patrol = PlatformPatrolFSM([PatrolPoint(1, 500, 2)], cfg, g)
    patrol.update(perception(), 10.)
    narrow = PlatformScanner({'life': [dict(type='m', x=x, cy=100, fh=1) for x in (100, 500)]}, g, cfg)
    wide = PlatformScanner({'life': [dict(type='m', x=x, cy=100, fh=1) for x in (100, 900)]}, g, cfg)
    assert narrow.next_action(perception(), patrol, 11.) is None
    assert wide.next_action(perception([mob()]), patrol, 11.) is None
    assert wide.next_action(perception(pid=2), patrol, 11.) is None


def test_empty_clear_deadline_cancels_scanning_and_releases_control(tmp_path):
    import threading
    loop, core, calls = wide_loop(tmp_path)
    entered = threading.Event()
    def walking(*a, **k):
        entered.set()
        loop._action_cancel.wait(1.)
        return False
    core.motion.walk_to_x = walking
    try:
        loop.tick(10.); assert entered.wait(1.)
        core.snapshot['timestamp'] = 14.8
        loop.tick(14.8)
        assert loop._action_cancel.is_set()
        loop.worker.join(1.)
        loop._poll_worker(15.)
        loop.patrol.update(core.snapshot, 15.)
        assert loop.patrol.state.value == 'move_next' and loop.patrol.last_fresh == 10.
    finally:
        loop.stop_session()


def test_scan_aborts_if_character_falls_off_source_platform(tmp_path):
    import threading
    loop, core, _ = wide_loop(tmp_path)
    entered = threading.Event()
    def walking(*a, **k):
        entered.set()
        loop._action_cancel.wait(1.)
        return False
    core.motion.walk_to_x = walking
    try:
        loop.tick(10.); assert entered.wait(1.)
        core.snapshot = perception([], pid=2, ts=10.2)
        loop.tick(10.2)
        assert loop._action_cancel.is_set()
        loop.worker.join(1.)
        loop._poll_worker(10.4)
        assert not loop.patrol.skipped and loop.patrol._failures == 0
    finally:
        loop.stop_session()


def test_scan_stops_as_soon_as_fresh_target_appears(tmp_path):
    import threading
    loop, core, _ = wide_loop(tmp_path)
    entered = threading.Event()
    def walking(*a, **k):
        entered.set()
        loop._action_cancel.wait(1.)
        return False
    core.motion.walk_to_x = walking
    try:
        loop.tick(10.); assert entered.wait(1.)
        core.snapshot = perception([mob()], ts=10.2)
        loop.tick(10.2)
        assert loop._action_cancel.is_set()
        loop.worker.join(1.)
        core.snapshot['timestamp'] = 10.4
        loop.tick(10.4)
        assert loop.worker is not None and loop._owner == 'combat'
        loop.worker.join(1.)
        assert core.driver.downs == ['attack']
    finally:
        loop.stop_session()
