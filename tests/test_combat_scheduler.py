"""动态调度合成回放；时间与耗时由调用方注入，不代替实机效率证据。"""
from src.common.config import load_config
from src.combat.memory import MobMemory
from src.combat.sites import SpawnPoint, WorkSite
from tests.test_combat import graph


def scheduler(sites, cfg):
    from src.combat.scheduler import SiteScheduler
    return SiteScheduler(sites, cfg)


class Costs:
    def __init__(self, times):
        self.times = times

    def predict_leg(self, pid, x, goal_pid, goal_x):
        return self.times.get((pid, goal_pid), self.times.get(goal_pid))


def scene():
    cfg = load_config()
    sites = [WorkSite(i, i+1, 100., (20., 400.), frozenset({i})) for i in range(3)]
    spawns = [SpawnPoint(i, i+1, 100., (i+1)*100., (20., 400.)) for i in range(3)]
    memory = MobMemory(spawns, sites, graph(), cfg, 0.)
    return sites, cfg, memory, {'platform': 1, 'x': 100.}


def clear_at(memory, now):
    for st in memory.spawn_states.values():
        st.last_cleared = now


def test_utility_selects_best_kills_per_second_not_biggest_expected_count():
    sites, cfg, memory, pose = scene()
    decision = scheduler(sites, cfg).select_next(memory, Costs({2: 5., 3: 25.}), pose, None, 0.)
    assert (decision.site_id, decision.reason) == (1, 'utility')


def test_unreachable_site_is_excluded_from_utility():
    sites, cfg, memory, pose = scene()
    decision = scheduler(sites, cfg).select_next(memory, Costs({2: None, 3: 5.}), pose, None, 0.)
    assert (decision.site_id, decision.reason) == (2, 'utility')


def test_low_utility_camps_at_current_site():
    sites, cfg, memory, pose = scene()
    decision = scheduler(sites, cfg).select_next(memory, Costs({2: 100., 3: 100.}), pose, 0, 0.)
    assert (decision.site_id, decision.reason) == (0, 'camp')


def test_recent_continuous_kill_stays_until_debt_appears():
    sites, cfg, memory, pose = scene()
    memory.site_states[0].last_kill = 108.
    sched = scheduler(sites, cfg)
    assert sched.select_next(memory, Costs({2: 1., 3: 1.}), pose, 0, 109.).reason == 'camp'
    assert sched.select_next(memory, Costs({2: 1., 3: 1.}), pose, 0, 110.001).reason == 'debt'


def test_clear_site_uses_stay_hysteresis_before_leaving():
    sites, cfg, memory, pose = scene()
    # 留守收益0.1；候选0.109不足20%优势，0.15才离开。
    sched = scheduler(sites, cfg)
    assert sched.select_next(memory, Costs({2: 4., 3: 20.}), pose, 0, 0.).reason == 'camp'
    assert sched.select_next(memory, Costs({2: 2.5, 3: 20.}), pose, 0, 0.).site_id == 1


def test_debt_threshold_strict_and_forces_reachable_covering_site():
    sites, cfg, memory, pose = scene()
    memory.spawn_states[0].last_cleared = 110.
    memory.spawn_states[2].last_cleared = 110.
    sched = scheduler(sites, cfg)
    assert sched.select_next(memory, Costs({2: 100., 3: 1.}), pose, 0, 110.).reason != 'debt'
    decision = sched.select_next(memory, Costs({2: 100., 3: 1.}), pose, 0, 110.001)
    assert (decision.site_id, decision.reason) == (1, 'debt')


def test_debt_tour_nearest_neighbor_is_cached_despite_changed_utility():
    sites, cfg, memory, pose = scene()
    memory.spawn_states[0].last_cleared = 111.
    costs = Costs({2: 5., 3: 10., (2, 3): 2.})
    sched = scheduler(sites, cfg)
    assert sched.select_next(memory, costs, pose, 0, 111.).site_id == 1
    assert sched.tour == [1, 2]
    costs.times[2] = 1000.; costs.times[3] = 0.
    assert sched.select_next(memory, costs, pose, 0, 112.).site_id == 1
    assert sched.tour == [1, 2]


def test_driveby_clear_removes_debt_site_without_fake_arrival_clear():
    sites, cfg, memory, pose = scene()
    memory.spawn_states[0].last_cleared = 111.
    sched = scheduler(sites, cfg)
    sched.select_next(memory, Costs({2: 5., 3: 10., (2, 3): 2.}), pose, 0, 111.)
    memory.spawn_states[1].last_cleared = 112.
    assert sched.select_next(memory, Costs({2: 5., 3: 10.}), pose, 0, 112.).site_id == 2
    sched.on_arrived(2, 113.)
    assert memory.debt_age(2, 113.) == 113.


def test_cross_layer_site_avoids_redundant_tour_visit():
    sites, cfg, memory, pose = scene()
    sites[1] = WorkSite(1, 2, 100., (20., 400.), frozenset({1, 2}))
    memory.spawn_states[0].last_cleared = 111.
    sched = scheduler(sites, cfg)
    assert sched.select_next(memory, Costs({2: 5., 3: 10.}), pose, 0, 111.).site_id == 1
    assert sched.tour == [1]


def test_arrived_debt_site_engages_until_clear_then_advances_without_debt_erasure():
    sites, cfg, memory, pose = scene()
    memory.spawn_states[0].last_cleared = 111.
    sched = scheduler(sites, cfg)
    sched.select_next(memory, Costs({2: 5., 3: 10., (2, 3): 2.}), pose, 0, 111.)
    sched.on_arrived(1, 112.)
    pose = {'platform': 2, 'x': 100.}
    assert sched.select_next(memory, Costs({2: 5., 3: 2.}), pose, 1, 112.).site_id == 1
    state = memory.site_states[1]
    state.last_observed = 115.; state.visible_fraction = 1.; state.last_empty_since = 112.
    assert sched.select_next(memory, Costs({3: 2.}), pose, 1, 115.).site_id == 2
    assert memory.debt_age(1, 115.) == 115.


def test_three_nav_failures_cool_down_and_expire_after_90_seconds():
    sites, cfg, memory, pose = scene()
    sched = scheduler(sites, cfg)
    sched.on_nav_failure(1, 0.); sched.on_nav_failure(1, 1.)
    assert sched.select_next(memory, Costs({2: 1., 3: 100.}), pose, None, 1.).site_id == 1
    sched.on_nav_failure(1, 2.)
    assert sched.select_next(memory, Costs({2: 1., 3: 100.}), pose, None, 91.99).reason == 'camp'
    clear_at(memory, 92.)
    assert sched.select_next(memory, Costs({2: 1., 3: 100.}), pose, None, 92.).site_id == 1


def test_successful_arrival_resets_consecutive_nav_failures():
    sites, cfg, memory, pose = scene()
    sched = scheduler(sites, cfg)
    sched.on_nav_failure(1, 0.); sched.on_nav_failure(1, 1.)
    sched.on_arrived(1, 2.)
    sched.on_nav_failure(1, 3.)
    assert sched.select_next(memory, Costs({2: 1., 3: 100.}), pose, None, 3.).site_id == 1


def test_all_sites_in_cooldown_camp_and_do_not_start_unreachable_timer():
    sites, cfg, memory, pose = scene()
    sched = scheduler(sites, cfg)
    for sid in range(3):
        for _ in range(3): sched.on_nav_failure(sid, 0.)
    assert sched.select_next(memory, Costs({1: None, 2: None, 3: None}), pose, 0, 89.).reason == 'camp'
    assert sched.unreachable_since is None


def test_all_sites_unreachable_requires_continuous_90_seconds_and_recovers():
    sites, cfg, memory, pose = scene()
    sched = scheduler(sites, cfg); costs = Costs({1: None, 2: None, 3: None})
    assert sched.select_next(memory, costs, pose, None, 0.).reason == 'camp'
    assert sched.select_next(memory, costs, pose, None, 89.99).reason == 'camp'
    assert sched.select_next(memory, costs, pose, None, 90.).reason == 'all_sites_unreachable'
    costs.times[2] = 5.
    assert sched.select_next(memory, costs, pose, None, 91.).reason == 'utility'
    costs.times[2] = None
    assert sched.select_next(memory, costs, pose, None, 92.).reason == 'camp'


def test_unreachable_debt_does_not_fall_back_to_profitable_non_debt_site():
    sites, cfg, memory, pose = scene()
    memory.spawn_states[0].last_cleared = 111.; memory.spawn_states[2].last_cleared = 111.
    sched = scheduler(sites, cfg)
    decision = sched.select_next(memory, Costs({1: 1., 2: None, 3: 1.}), pose, 0, 111.)
    assert (decision.site_id, decision.reason) == (0, 'camp')


def test_failure_reason_and_status_supply_tour_expected_and_events():
    sites, cfg, memory, pose = scene()
    sched = scheduler(sites, cfg)
    sched.on_nav_failure(1, 0.)
    decision = sched.select_next(memory, Costs({2: 100., 3: 5.}), pose, None, 0.)
    assert (decision.site_id, decision.reason) == (2, 'failure')
    assert sched.expected_top[0]['site_id'] == 2
    assert any(e['kind'] == 'site_selected' for e in sched.events)
