"""纯记忆合成验证：看到、到达、部分视野都不能当整区清空。"""
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.topology.model import Foothold, Platform, TopologyGraph


def setup_memory(overlap=False, zone=(0, 100)):
    from src.combat.memory import MobMemory
    graph = TopologyGraph('test', {
        i: Platform(i, [Foothold(i, 0, 0, 0, i*100, 1000, i*100, 0, 0)]) for i in (1, 2)
    }, [], [])
    spawns = [SimpleNamespace(id=0, platform_id=1, x=50, cy=100, zone=zone),
              SimpleNamespace(id=1, platform_id=2 if not overlap else 1, x=50, cy=200 if not overlap else 100, zone=zone)]
    sites = [SimpleNamespace(id=i, platform_id=i+1, anchor_x=50, window=(0, 100),
                             hittable=frozenset({i})) for i in (0, 1)]
    cfg = load_config()
    cfg['view']['margin_px'] = 0
    return MobMemory(spawns, sites, graph, cfg, 0), cfg


def p(now, mobs=(), found=True, frame=None):
    return dict(timestamp=now, frame_id=now if frame is None else frame, stale=False, error='',
                player=dict(found=found), pose=dict(ok=True, x=50, feet_y=100, platform=1), mobs=list(mobs))


def mob(track=1, pid=2, x=50, action='stand', inside=False):
    return dict(track_id=track, platform_id=pid, world=(x, pid*100), fresh=True,
                action=action, in_range=inside)


def rect(lo=-20, hi=120):
    from src.combat.view import ViewRect
    return ViewRect(lo, hi, 0, 300)


def test_cross_platform_live_seen_does_not_clear_debt():
    memory, _ = setup_memory()
    memory.observe(p(1, [mob()]), rect(), 1)
    memory.observe(p(3, [mob()]), rect(), 3)
    assert memory.site_states[1].live_now == 1
    assert memory.debt_age(1, 3) == 3
    assert not memory.site_clear(1, 3)


def test_expected_prior_monotonic_capped_after_observation():
    memory, cfg = setup_memory()
    assert memory.expected(0, 1) == cfg['spawn']['prior_fill']
    memory.observe(p(1), rect(), 1)
    values = [memory.expected(0, t) for t in (1, 2, 5, 1000)]
    assert values == sorted(values)
    assert values[0] == 0 and values[-1] <= 1


def test_full_zone_stitch_inside_three_seconds_and_empty_only():
    memory, _ = setup_memory(zone=(0, 200))
    memory.observe(p(1), rect(0, 100), 1)
    assert memory.debt_age(0, 1) == 1
    memory.observe(p(2), rect(100, 200), 2)
    assert memory.debt_age(0, 2) == 0
    assert memory.spawn_states[0].clear_count == 1


def test_eighty_percent_is_not_full_zone_confirmation():
    memory, _ = setup_memory()
    for now in (1, 2, 3):
        memory.observe(p(now), rect(0, 80), now)
    assert memory.debt_age(0, 3) == 3
    assert memory.spawn_states[0].clear_count == 0


def test_stitch_expires_and_live_observation_invalidates_prior_empty_piece():
    memory, _ = setup_memory(zone=(0, 200))
    memory.observe(p(1), rect(0, 100), 1)
    memory.observe(p(5), rect(100, 200), 5)
    assert memory.debt_age(0, 5) == 5
    memory.observe(p(6, [mob(pid=1)]), rect(0, 100), 6)
    memory.observe(p(7), rect(100, 200), 7)
    assert memory.debt_age(0, 7) == 7


def test_die_once_and_cross_layer_kill_clears_only_associated_spawn():
    memory, _ = setup_memory()
    memory.observe(p(1, [mob()]), rect(), 1)
    memory.observe(p(2, [mob(action='die1')]), rect(), 2)
    memory.on_kill(1, (50, 200), 2)
    memory.observe(p(3, [mob(action='die2')]), rect(), 3)
    assert memory.site_states[1].kills == 1
    assert memory.spawn_states[1].kill_clear_count == 1


def test_overlapping_spawn_zones_do_not_clear_all_debts_from_one_kill():
    memory, _ = setup_memory(overlap=True)
    memory.observe(p(1, [mob(pid=1)]), rect(), 1)
    memory.on_kill(1, (50, 100), 1.1)
    assert memory.debt_age(0, 1.1) == 1.1
    assert memory.debt_age(1, 1.1) == 1.1


@pytest.mark.parametrize('invalid', ['unknown_player', 'stale', 'duplicate', 'backward', 'old_timestamp'])
def test_invalid_observation_does_not_extend_site_empty_interval(invalid):
    memory, _ = setup_memory()
    memory.observe(p(1), rect(), 1)
    observation = p(3)
    if invalid == 'unknown_player': observation['player']['found'] = False
    if invalid == 'stale': observation['stale'] = True
    if invalid == 'duplicate': observation['frame_id'] = 1
    if invalid == 'backward': observation['timestamp'] = .5
    if invalid == 'old_timestamp': observation['timestamp'] = 1
    memory.observe(observation, rect(), 3)
    assert not memory.site_clear(0, 3)


def test_site_empty_interval_breaks_without_window_visibility_or_any_inside_live():
    memory, _ = setup_memory()
    memory.observe(p(1), rect(), 1)
    memory.observe(p(2), rect(500, 600), 2)
    memory.observe(p(3), rect(), 3)
    assert not memory.site_clear(0, 3)
    memory.observe(p(5, [mob(inside=True)]), rect(), 5)
    assert not memory.site_clear(0, 5)


def test_track_history_and_zone_pieces_are_bounded():
    memory, _ = setup_memory()
    for frame in range(1, 1001):
        memory.observe(p(frame*.1, [mob(track=frame)]), rect(), frame*.1)
    assert len(memory.tracks) <= 256
    assert all(len(state.pieces) <= 256 for state in memory.spawn_states.values())


def test_overlapping_site_window_still_sees_live_assigned_to_other_site():
    memory, _ = setup_memory()
    memory.site_by_id[1] = SimpleNamespace(id=1, platform_id=1, anchor_x=70,
                                          window=(0,100), hittable=frozenset({0}))
    for now in (1,1.2,1.4,1.6,1.8,2,2.2,2.4,2.6,2.8,3):
        memory.observe(p(now,[mob(pid=1,x=50)]),rect(),now)
    assert not memory.site_clear(1,3)


def test_unique_track_remains_bounded_without_forgetting_death_deduplication():
    memory, _ = setup_memory()
    memory.observe(p(1,[mob()]),rect(),1)
    memory.on_kill(1,(50,200),1)
    for track in range(2,4100):
        memory.on_kill(track,(50,200),1)
    memory.on_kill(1,(50,200),1)
    assert memory.site_states[1].kills == 1


def test_continuous_new_observations_clear_site_after_two_seconds():
    memory, _ = setup_memory()
    for frame in range(11):
        now=1+frame*.2
        memory.observe(p(now),rect(),now)
    assert memory.site_clear(0,3)
    assert not memory.site_clear(0,4)


def test_invalid_gap_cannot_reuse_empty_zone_pieces():
    memory,_ = setup_memory(zone=(0,200))
    memory.observe(p(1),rect(0,100),1)
    memory.observe(p(1.2,found=False),None,1.2)
    memory.observe(p(1.4),rect(100,200),1.4)
    assert memory.spawn_states[0].clear_count == 0


def test_cross_layer_kill_progress_is_recorded_without_same_layer_site():
    memory, _ = setup_memory()
    memory.site_by_id.pop(1)
    memory.site_states.pop(1)
    memory.sites = list(memory.site_by_id.values())
    memory.site_by_id[0] = SimpleNamespace(id=0,platform_id=1,anchor_x=50,window=(0,100),
                                         hittable=frozenset({0,1}),hittable_platforms=frozenset({1,2}))
    m = mob()
    m['world_bbox'] = (30,150,40,50)
    memory.observe(p(1,[m]),rect(),1)
    memory.on_kill(1,(50,200),1.1)
    assert memory.site_states[0].kills == 1
    assert memory.site_states[0].last_kill == 1.1
    assert memory.spawn_states[0].kill_clear_count == 0
    assert memory.spawn_states[1].kill_clear_count == 1
