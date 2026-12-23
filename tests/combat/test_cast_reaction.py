"""出手提速：技能框内活怪有变化立刻叫醒战斗循环；记录进框 → 按键、怪没了 → 松键的延迟。"""
import threading
import time
from types import SimpleNamespace as NS

from src.combat.cast import cast_latency, release_latency
from src.perception.attack import AttackView
from src.perception.engine import PerceptionLoop, PerceptionSnapshot


def snapshot(in_range, mobs):
    return PerceptionSnapshot(observation=None, self_obs=None,
                              mobs=tuple(NS(track_id=t, action=a) for t, a in mobs),
                              attack=AttackView(None, None, tuple(in_range), None),
                              processing_ms=0., error='', fresh_s=.5, stale_s=.5)


def test_in_range_times_and_changes_are_tracked_per_live_mob():
    loop = PerceptionLoop(None, None)
    snap, changed = loop._track_in_range(snapshot([], [(1, 'move')]), 1.0)
    assert not changed and snap.in_range_since == () and snap.in_range_empty_since is None
    snap, changed = loop._track_in_range(snapshot([1], [(1, 'move')]), 1.1)
    assert changed and dict(snap.in_range_since) == {1: 1.1}
    snap, changed = loop._track_in_range(snapshot([1], [(1, 'move')]), 1.2)
    assert not changed and dict(snap.in_range_since) == {1: 1.1}          # 仍记第一次进框
    snap, changed = loop._track_in_range(snapshot([1, 2], [(1, 'move'), (2, 'stand')]), 1.3)
    assert changed and dict(snap.in_range_since) == {1: 1.1, 2: 1.3}      # 新怪进框
    snap, changed = loop._track_in_range(snapshot([2], [(2, 'stand')]), 1.4)
    assert not changed                                                   # 还有怪：继续按住，不必叫醒
    # 判死的怪不算框内活怪：框里只剩死怪就是「全没了」
    snap, changed = loop._track_in_range(snapshot([2], [(2, 'die_hp')]), 1.5)
    assert changed and snap.in_range_since == () and snap.in_range_empty_since == 1.5


def test_die_vanished_sets_empty_since_and_preserves_in_range_since_on_recovery():
    """12-22 方案A：唯一活怪标上 die_vanished 时立即触发 empty_since 并保留进框时刻；误报恢复时清掉 empty_since。"""
    loop = PerceptionLoop(None, None)
    def snap_with(mobs):
        return PerceptionSnapshot(observation=None, self_obs=None,
                                  mobs=tuple(mobs),
                                  attack=AttackView(None, None, tuple(m.track_id for m in mobs), None),
                                  processing_ms=0., error='', fresh_s=.5, stale_s=.5)
    s1, ch1 = loop._track_in_range(snap_with([NS(track_id=7, action='move', die_vanished=False)]), 1.0)
    assert ch1 and dict(s1.in_range_since) == {7: 1.0} and s1.in_range_empty_since is None
    s2, ch2 = loop._track_in_range(snap_with([NS(track_id=7, action='hit_suspect', die_vanished=True)]), 1.25)
    assert ch2 and dict(s2.in_range_since) == {7: 1.0} and s2.in_range_empty_since == 1.25
    # 误报后怪重新露头：清掉 empty_since 且沿用原进框时刻 1.0（不重新等 sudden 延迟）
    s3, ch3 = loop._track_in_range(snap_with([NS(track_id=7, action='stand', die_vanished=False)]), 1.35)
    assert ch3 and dict(s3.in_range_since) == {7: 1.0} and s3.in_range_empty_since is None


def test_snapshot_brief_carries_the_timestamps():
    snap = snapshot([1], [(1, 'move')])
    snap = PerceptionSnapshot(**{**snap.__dict__, 'in_range_since': ((1, 2.5),), 'in_range_empty_since': None})
    view = {'attack': {'in_range_since': dict(snap.in_range_since), 'empty_since': None}, 'timestamp': 2.6}
    assert cast_latency(view, 2.75, [1, 9]) == {'reaction_s': .25, 'frame_age_s': .15}
    # 怪一直在框里，中途被撞开松了键：从松键那一刻重新算，原始等待另记
    assert cast_latency(view, 3.5, [1], released_at=3.3) == {'reaction_s': .2, 'since_first_s': 1.,
                                                             'frame_age_s': .9}
    assert cast_latency(view, 2.75, [1], released_at=2.0) == {'reaction_s': .25, 'frame_age_s': .15}
    assert release_latency({'attack': {'empty_since': 3.0}}, 3.12) == .12
    assert release_latency({'attack': {'empty_since': None}}, 3.12) is None


def test_combat_loop_reruns_at_once_when_perception_changes_during_a_tick():
    from src.combat.loop import CombatLoop
    loop = CombatLoop.__new__(CombatLoop)
    loop._halt, loop._wake, loop._lock = threading.Event(), threading.Event(), threading.RLock()
    loop._perception_changes, loop.period, loop.running = 0, 10., False
    calls = []

    def tick():
        calls.append(time.perf_counter())
        if len(calls) == 1:
            loop.wake()            # 本拍中途感知有变化：clear 会吞掉这次唤醒
        else:
            loop._halt.set()
    loop.tick = tick
    worker = threading.Thread(target=CombatLoop.run, args=(loop,), daemon=True)
    worker.start()
    worker.join(2.)
    assert len(calls) == 2 and calls[1] - calls[0] < 1.      # 不等 10s 的下一拍


def test_recovery_check_ticks_quickly():
    """脱困动作结束后的核验期间每 0.05s 检查一次，不按 5 次/秒等两拍才交还战斗。"""
    from types import SimpleNamespace as NS
    from src.combat.loop import CombatLoop, RECOVERY_CHECK_TICK_S
    loop = CombatLoop.__new__(CombatLoop)
    loop._halt, loop._wake, loop._lock = threading.Event(), threading.Event(), threading.RLock()
    loop._perception_changes, loop.period, loop.running, loop.paused = 0, 10., True, None
    loop.recovery = NS(_phase='check')
    loop.caster = NS(hold_mode=True, last_cast_time=None)
    calls = []

    def tick():
        calls.append(time.perf_counter())
        if len(calls) == 3:
            loop._halt.set()
    loop.tick = tick
    worker = threading.Thread(target=CombatLoop.run, args=(loop,), daemon=True)
    worker.start()
    worker.join(2.)
    assert len(calls) == 3 and calls[2] - calls[0] < 10 * RECOVERY_CHECK_TICK_S


def test_tap_mode_cast_adds_right_skewed_interval_jitter():
    import random
    from src.combat.cast import CastController
    from src.common.config import load_config
    from src.input.humanize import HoldSampler
    from tests.combat.test_combat import Driver, mob, perception

    cfg = load_config()
    cfg['combat']['attack_mode'] = 'tap'
    cfg['combat']['attack_reaction']['enabled'] = False
    clock = [10.0]
    drv = Driver()
    drv.holds = HoldSampler({'tap_interval_jitter': [15, 42, 115], 'attack': [40, 60, 110]}, rng=random.Random(7))
    caster = CastController(drv, cfg, clock=lambda: clock[0], wait=lambda dt: clock.__setitem__(0, clock[0] + dt))
    p = perception([mob(1, 500, in_range=True)], x=500)
    intervals = []
    for _ in range(20):
        res = caster.cast(p)
        assert res['ok']
        intervals.append(caster._tap_interval_s - caster.interval_s)
        assert not caster.ready(caster.last_cast_time + caster.interval_s + 0.005)
        clock[0] = caster.last_cast_time + caster._tap_interval_s + 0.001
        assert caster.ready(clock[0])
    assert all(0.015 <= j <= 0.115 for j in intervals) and len({round(j, 4) for j in intervals}) > 10
