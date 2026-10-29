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
                self=dict(position='visual' if found else 'unusable', seen=found),
                pose=dict(ok=True, x=50, feet_y=100, platform=1), mobs=list(mobs))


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
    if invalid == 'unknown_player': observation['self']['position'] = 'unusable'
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
    m['world_bbox'] = (30,145,40,55)  # Positive overlap with WZ bottom70 minus approach margin20.
    memory.observe(p(1,[m]),rect(),1)
    memory.on_kill(1,(50,200),1.1)
    assert memory.site_states[0].kills == 1
    assert memory.site_states[0].last_kill == 1.1
    assert memory.spawn_states[0].kill_clear_count == 0
    assert memory.spawn_states[1].kill_clear_count == 1


def typed_memory(types=('0000001', '0000002'), zones=None):
    """局部视野不覆盖整个活动区，避免空区更新掩盖身份断言。"""
    from src.combat.memory import MobMemory
    memory, cfg = setup_memory(overlap=True)
    zones = zones or [(0, 100)] * len(types)
    spawns = [SimpleNamespace(id=i, platform_id=1, x=50, cy=100,
                              zone=zone, mob_id=kind)
              for i, (kind, zone) in enumerate(zip(types, zones))]
    sites = [SimpleNamespace(**dict(vars(site), hittable=site.hittable & set(range(len(types)))))
             for site in memory.sites]
    return MobMemory(spawns, sites, memory.graph, cfg, 0)


def typed_observe(memory, now, kind='0000001', x=50, track=1, pid=1):
    memory.observe(p(now, [dict(mob(track, pid, x), mob_id=kind)]), rect(0, 10), now)


def test_identity_known_type_uniquely_clears_overlapping_birth():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.on_kill(1, (50, 100), 1.1)
    assert memory.spawn_states[0].kill_clear_count == 1
    assert memory.spawn_states[1].clear_count == 0


def test_identity_candidates_intersect_continuous_track_history():
    memory = typed_memory(('0000001',) * 3, [(0, 60), (0, 100), (40, 100)])
    typed_observe(memory, 1, x=20)
    typed_observe(memory, 1.2, x=80)
    memory.on_kill(1, (80, 100), 1.3)
    assert [s.kill_clear_count for s in memory.spawn_states.values()] == [0, 1, 0]
    assert memory.tracks[1]['unique_since'] == 1.2


def test_identity_retains_unique_origin_when_entering_overlap():
    memory = typed_memory(('0000001',) * 2, [(0, 100), (40, 100)])
    typed_observe(memory, 1, x=20)
    typed_observe(memory, 1.2, x=50)
    assert memory.tracks[1]['spawn_candidates'] == frozenset({0})
    memory.on_kill(1, (50, 100), 1.3)
    assert memory.spawn_states[0].kill_clear_count == 1
    assert memory.spawn_states[1].clear_count == 0


@pytest.mark.parametrize('conflict', ['type', 'zone', 'platform'])
def test_identity_conflict_cannot_rebind_and_clear_another_birth(conflict):
    memory = typed_memory(zones=[(0, 40), (60, 100)])
    typed_observe(memory, 1, x=20)
    if conflict == 'type': typed_observe(memory, 1.2, kind='0000002', x=80)
    if conflict == 'zone': typed_observe(memory, 1.2, x=80)
    if conflict == 'platform': typed_observe(memory, 1.2, x=20, pid=2)
    memory.on_kill(1, memory.tracks[1]['world'], 1.3)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())
    assert memory.tracks[1]['identity_conflict']
    assert any(e['kind'] == 'identity_conflict' for e in memory.events)


def test_identity_conflict_persists_until_observation_segment_breaks():
    memory = typed_memory()
    typed_observe(memory, 1)
    typed_observe(memory, 1.2, kind='0000002')
    typed_observe(memory, 1.4)
    memory.on_kill(1, (50, 100), 1.5)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())


@pytest.mark.parametrize('gap', ['invalid', 'stale_time'])
def test_identity_gap_cannot_reuse_pre_gap_unique_origin(gap):
    memory = typed_memory(('0000001',) * 2, [(0, 100), (40, 100)])
    typed_observe(memory, 1, x=20)
    if gap == 'invalid': memory.observe(p(1.1, found=False), None, 1.1)
    now = 1.2 if gap == 'invalid' else 1.6
    typed_observe(memory, now, x=50)
    memory.on_kill(1, (50, 100), now + .1)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())
    assert memory.tracks[1]['spawn_candidates'] == frozenset({0, 1})


def test_identity_invalid_observation_blocks_direct_death_clear():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.observe(p(1.1, found=False), None, 1.1)
    memory.on_kill(1, (50, 100), 1.2)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())


def test_identity_unknown_type_keeps_all_possible_births():
    memory = typed_memory()
    typed_observe(memory, 1, kind=None)
    assert memory.tracks[1]['spawn_candidates'] == frozenset({0, 1})
    memory.on_kill(1, (50, 100), 1.1)
    assert all(s.clear_count == 0 for s in memory.spawn_states.values())


def test_identity_unknown_map_type_cannot_be_excluded():
    memory = typed_memory(('0000001', None))
    typed_observe(memory, 1)
    assert memory.tracks[1]['spawn_candidates'] == frozenset({0, 1})


def test_identity_two_ambiguous_deaths_do_not_consume_two_birth_slots():
    memory = typed_memory(('0000001',) * 2)
    for track, now in ((1, 1), (2, 1.2)):
        typed_observe(memory, now, track=track)
        memory.on_kill(track, (50, 100), now + .01)
    assert all(s.clear_count == 0 for s in memory.spawn_states.values())
    assert len([e for e in memory.events if e['kind'] == 'ambiguous_death']) == 2


def test_identity_live_other_type_still_blocks_empty_zone_confirmation():
    memory = typed_memory()
    memory.observe(p(1, [dict(mob(pid=1), mob_id='0000001')]), rect(), 1)
    assert all(s.observation_clear_count == 0 for s in memory.spawn_states.values())


def test_identity_duplicate_poll_does_not_erase_recent_identity_or_refresh_it():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.observe(p(1, [dict(mob(pid=1), mob_id='0000001')]), rect(0, 10), 1.2)
    assert memory.tracks[1]['timestamp'] == 1
    memory.on_kill(1, (50, 100), 1.3)
    assert memory.spawn_states[0].kill_clear_count == 1


def test_identity_death_type_conflict_cannot_clear_known_live_origin():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.observe(p(1.2, [dict(mob(pid=1, action='die1'), mob_id='0000002')]), rect(0, 10), 1.2)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())
    assert any(e['kind'] == 'identity_conflict' for e in memory.events)


def test_identity_clear_event_preserves_trace_evidence_and_death_deduplication():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.on_kill(1, (50, 100), 1.2)
    memory.on_kill(1, (50, 100), 1.3)
    events = [e for e in memory.events if e['kind'] == 'spawn_cleared']
    assert len(events) == 1
    evidence = events[0]['identity']
    assert evidence['session_start'] == 0
    assert evidence['track_id'] == 1
    assert evidence['mob_id'] == '0000001'
    assert evidence['spawn_candidates'] == [0]
    assert evidence['last_live'] == evidence['unique_since'] == 1


def test_identity_death_after_three_seconds_cannot_use_stale_origin():
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.on_kill(1, (50, 100), 4.001)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())
    assert any(e['kind'] == 'identity_invalidated' and e['reason'] == 'expired'
               for e in memory.events)


def test_identity_first_visible_track_does_not_clear_or_claim_spawn_event():
    memory = typed_memory()
    typed_observe(memory, 1)
    assert all(s.clear_count == 0 for s in memory.spawn_states.values())
    assert memory.tracks[1]['segment_start'] == 1
    assert not any(e['kind'] == 'spawn_born' for e in memory.events)


def test_identity_death_known_type_must_match_origin_even_if_live_type_unknown():
    memory = typed_memory(('0000001',))
    typed_observe(memory, 1, kind=None)
    memory.observe(p(1.2, [dict(mob(pid=1, action='die1'), mob_id='0000002')]), rect(0, 10), 1.2)
    assert memory.spawn_states[0].kill_clear_count == 0
    assert any(e['kind'] == 'identity_conflict' for e in memory.events)


def test_identity_invalid_frame_then_recovery_starts_new_segment_without_old_conflict():
    memory = typed_memory()
    typed_observe(memory, 1)
    typed_observe(memory, 1.2, kind='0000002')
    memory.observe(p(1.3, found=False), None, 1.3)
    typed_observe(memory, 1.4, kind='0000002')
    assert memory.tracks[1]['segment_start'] == 1.4
    assert not memory.tracks[1]['identity_conflict']
    memory.on_kill(1, (50, 100), 1.5)
    assert memory.spawn_states[1].kill_clear_count == 1
    assert any(e['kind'] == 'identity_conflict' for e in memory.events)


@pytest.mark.parametrize('world,reason', [((200, 100), 'death_outside_origin_zone'),
                                         ((50, 200), 'death_platform_changed')])
def test_identity_death_location_contradiction_cannot_clear_origin(world, reason):
    memory = typed_memory()
    typed_observe(memory, 1)
    memory.on_kill(1, world, 1.2)
    assert all(s.kill_clear_count == 0 for s in memory.spawn_states.values())
    assert any(e['kind'] == 'identity_conflict' and e['reason'] == reason for e in memory.events)
