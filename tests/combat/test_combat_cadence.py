"""Attack cadence with a virtual clock; never sends input to the game."""
import pytest

from src.combat.cast import CastController
from src.combat.fsm import CombatFSM
from src.common.config import load_config
from tests.combat.test_combat import Driver, graph, mob, perception
from tests.combat.test_combat_integration import loop as make_loop
from tests.combat.test_combat_sweep import scene, frame


@pytest.fixture(autouse=True)
def tap_mode_for_legacy_cadence_tests(monkeypatch):
    original = load_config
    def tap_config(*args, **kwargs):
        cfg = original(*args, **kwargs)
        cfg['combat']['attack_mode'] = 'tap'
        return cfg
    monkeypatch.setattr(__name__ + '.load_config', tap_config)
    monkeypatch.setattr('tests.combat.test_combat_integration.load_config', tap_config)


@pytest.mark.parametrize('skill_ms,cooldown_ms,expected', [(300, 0, .3), (300, 600, .6), (1200, 0, 1.2)])
def test_caster_and_fsm_honor_configured_interval(skill_ms, cooldown_ms, expected):
    cfg = load_config()
    cfg['skills']['thunderbolt']['cast_interval_ms'] = skill_ms
    cfg['combat']['cooldown_ms'] = cooldown_ms
    clock = [10.]
    caster = CastController(Driver(), cfg, clock=lambda: clock[0], wait=lambda _: False)
    fsm = CombatFSM(graph(), cfg)
    p = perception([mob()])
    fsm.update(p, clock[0])
    assert fsm.get_action().kind == 'cast'
    fsm.complete_action(caster.cast(p), clock[0])
    assert caster.interval_s == fsm.interval_s == expected
    clock[0] = 10. + expected - .001
    assert not caster.cast(p)['ok']
    fsm.update(p, clock[0])
    assert fsm.get_action() is None
    clock[0] = 10. + expected
    fsm.update(p, clock[0])
    assert fsm.get_action().kind == 'cast'
    assert caster.cast(p)['ok']


@pytest.mark.parametrize('strategy', ['sweep', None])
def test_session_start_uses_skill_interval_without_global_default_floor(tmp_path, strategy):
    loop, core = make_loop(tmp_path)
    core.cfg['skills']['thunderbolt']['cast_interval_ms'] = 300
    try:
        loop.start_session(True, strategy=strategy)
        assert loop.caster.interval_s == loop.fsm.interval_s == .3
    finally:
        loop.stop_session()


class VirtualHalt:
    def __init__(self, clock, end):
        self.clock, self.end = clock, end
        self.waits = []
        self.notified = False

    def clear(self):
        self.notified = False

    def set(self):
        self.notified = True

    def is_set(self):
        return self.clock[0] >= self.end

    def wait(self, duration):
        self.waits.append(duration)
        assert len(self.waits) < 100, 'expired attack deadline must not busy-spin'
        self.clock[0] += duration


@pytest.mark.parametrize('blocked', [None, 'no_target', 'stale', 'airborne', 'focus_lost', 'stopped'])
def test_real_sweep_loop_wakes_at_cast_deadline_and_rechecks_gates(tmp_path, monkeypatch, blocked):
    clock = [10.]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    loop.caster.clock = lambda: clock[0]
    loop.caster.wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    loop._halt = loop._wake = VirtualHalt(clock, 12.7)
    original_tick = loop.tick

    def tick():
        frame(core, clock[0], [] if blocked == 'no_target' and clock[0] > 10 else [mob()])
        if clock[0] > 10:
            if blocked == 'stale': core.snapshot['stale'] = True
            if blocked == 'airborne': core.snapshot['pose']['grounded'] = False
            if blocked == 'focus_lost': core.foreground = False
            if blocked == 'stopped': loop.stop_session()
        original_tick()

    loop.tick = tick
    try:
        loop.run()
        times = [e['cast_time'] for e in core.events if e.get('kind') == 'cast']
        if blocked:
            assert times == [10.]
            assert loop._halt.waits[-1] == pytest.approx(.2)
        else:
            assert times == pytest.approx([10., 10.578, 11.156, 11.734, 12.312])
    finally:
        loop.stop_session()


def test_deadline_crossed_during_tick_is_rechecked_without_full_period_delay(tmp_path, monkeypatch):
    clock = [10.]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    loop, core = make_loop(tmp_path)
    loop.running = True
    loop.caster.last_cast_time = 9.47  # ready at 10.10
    loop._halt = loop._wake = VirtualHalt(clock, 10.5)
    ticks = []

    def tick():
        ticks.append(clock[0])
        if len(ticks) == 1:
            clock[0] += .15

    loop.tick = tick
    loop.run()
    assert ticks[:2] == pytest.approx([10., 10.15])
    assert loop._halt.waits[1] == pytest.approx(.2)


def test_async_keydown_after_wait_selected_wakes_short_interval(tmp_path, monkeypatch):
    clock = [10.]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    loop, core = make_loop(tmp_path)
    loop.running = True
    loop.caster.interval_s = .12
    loop.caster.clock = lambda: clock[0]
    loop.caster.wait = lambda _: False
    ticks = []
    loop.tick = lambda: ticks.append(clock[0])

    class AsyncKeydown(VirtualHalt):
        injected = False

        def wait(self, duration):
            if not self.injected:
                self.injected = True
                end = clock[0] + duration
                clock[0] += .01
                assert loop.caster.cast(perception([mob()]))['ok']
                if not self.notified:
                    clock[0] = end
                return
            super().wait(duration)

    loop._halt = loop._wake = AsyncKeydown(clock, 10.4)
    loop.run()
    assert ticks[:3] == pytest.approx([10., 10.01, 10.13])
