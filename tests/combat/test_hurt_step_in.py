"""框内仍有别的怪时对框外同层残怪的顺步靠拢补刀测试（纯 Python 离线测试）。"""
from copy import deepcopy

from src.combat.chase import plan_hurt_step_in
from src.common.config import load_config
from src.topology.model import Foothold, Platform
from tests.combat.test_combat import mob, perception


def _ice_cfg():
    cfg = load_config()
    cfg['combat']['skill'] = 'ice_strike'
    cfg['skills']['ice_strike'] = dict(
        deepcopy(cfg['skills']['thunderbolt']),
        skill_id=2211002,
        needs_facing=False,
        range={'lt': [-200.0, -150.0], 'rb': [200.0, 150.0]},
        cast_interval_ms=1150,
        cast_recovery_ms=780,
    )
    return cfg


def _plat(x_min=-400.0, x_max=900.0, y=81.0):
    return Platform(15, [Foothold(1, 0, 0, x_min, y, x_max, y, 0, 0)])


def _mob(tid, x, y=81.0, in_range=True):
    return dict(
        mob(tid, x=x, in_range=in_range),
        world=(float(x), float(y)),
        world_bbox=(float(x) - 10.0, float(y) - 30.0, 20.0, 30.0),
    )


def test_hurt_step_in_waits_for_out_s_then_steps_to_capture_hurt_mob():
    cfg = _ice_cfg()
    plat = _plat()
    # Player at x=200; m1 in_range at +120 (x=320); hurt mob m2 pushed out on left at -250 (x=-50, gap=50px)
    m_in = _mob(1, x=320, y=81, in_range=True)
    m_out = _mob(2, x=-50, y=81, in_range=False)
    p = perception([m_in, m_out], x=200)

    # Left outside < hurt_step_out_s (0.7s) -> wait
    assert plan_hurt_step_in(
        p, plat, (-400.0, 900.0), cfg, now=10.5, hurt={2}, hurt_out_since={2: 10.0},
    ) is None

    # Left outside >= 0.7s -> steps left so m2 (-50) enters box by >= 35px (<= 165px away) while keeping m1 (320) in box if possible
    plan = plan_hurt_step_in(
        p, plat, (-400.0, 900.0), cfg, now=10.8, hurt={2}, hurt_out_since={2: 10.0},
    )
    assert plan is not None
    assert plan.goal_x < 200.0
    assert abs(plan.goal_x - (-50.0)) <= 200.0 - 35.0
    assert 30.0 <= abs(plan.goal_x - 200.0) <= 180.0
    assert plan.hurt == 1 and plan.hits == 2
    assert [t.track_id for t in plan.targets] == [2]


def test_hurt_step_in_avoids_landing_on_close_collision_mob():
    cfg = _ice_cfg()
    plat = _plat()
    # Player at x=200; m_out hurt on right at x=460 (gap=60); m_blocker at x=290 makes offset=165 (295) collide (< 55px)
    m_in = _mob(1, x=180, y=81, in_range=True)
    m_blocker = _mob(3, x=290, y=81, in_range=True)
    m_out = _mob(2, x=460, y=81, in_range=False)
    p = perception([m_in, m_blocker, m_out], x=200)

    plan = plan_hurt_step_in(
        p, plat, (-400.0, 900.0), cfg, now=12.0, hurt={2}, hurt_out_since={2: 10.0},
    )
    assert plan is not None
    assert abs(plan.goal_x - 290.0) >= 55.0
    assert abs(plan.goal_x - 460.0) <= 200.0 - 35.0


def test_hurt_step_in_filters_unhurt_wrong_layer_far_and_in_range():
    cfg = _ice_cfg()
    plat = _plat()

    # Non-hurt mob outside -> None
    p_unhurt = perception([_mob(1, x=220, y=81, in_range=True), _mob(2, x=-50, y=81, in_range=False)], x=200)
    assert plan_hurt_step_in(p_unhurt, plat, (-400.0, 900.0), cfg, now=12.0, hurt={1}, hurt_out_since={}) is None

    # Wrong vertical layer (|dy| > 55) -> None
    p_layer = perception([_mob(1, x=220, y=81, in_range=True), _mob(2, x=-50, y=200, in_range=False)], x=200)
    assert plan_hurt_step_in(p_layer, plat, (-400.0, 900.0), cfg, now=12.0, hurt={2}, hurt_out_since={2: 10.0}) is None

    # Too far (> reach + 150 = 350 -> x < -150) -> None
    p_far = perception([_mob(1, x=220, y=81, in_range=True), _mob(2, x=-200, y=81, in_range=False)], x=200)
    assert plan_hurt_step_in(p_far, plat, (-400.0, 900.0), cfg, now=12.0, hurt={2}, hurt_out_since={2: 10.0}) is None

    # Hurt mob already in_range -> None
    p_in = perception([_mob(1, x=220, y=81, in_range=True), _mob(2, x=350, y=81, in_range=True)], x=200)
    assert plan_hurt_step_in(p_in, plat, (-400.0, 900.0), cfg, now=12.0, hurt={2}, hurt_out_since={}) is None

    # Disabled via config -> None
    cfg_off = deepcopy(cfg)
    cfg_off['combat']['chase']['hurt_step_enabled'] = False
    p_out = perception([_mob(1, x=320, y=81, in_range=True), _mob(2, x=-50, y=81, in_range=False)], x=200)
    assert plan_hurt_step_in(p_out, plat, (-400.0, 900.0), cfg_off, now=12.0, hurt={2}, hurt_out_since={2: 10.0}) is None

    # Constrained bounds preventing min_walk -> None
    assert plan_hurt_step_in(p_out, plat, (180.0, 400.0), cfg, now=12.0, hurt={2}, hurt_out_since={2: 10.0}) is None


def test_anchor_tick_tracks_hurt_out_since_dispatches_and_early_stops_hurt_step_in():
    from types import SimpleNamespace
    from src.combat.control.route import RouteMixin
    from src.combat.patrol.single import SinglePlatformPatrol

    cfg = _ice_cfg()
    plat = _plat()
    plan = SimpleNamespace(
        platform_id=15,
        point=None,
        anchor=False,
        chase=True,
        chase_bounds=(-400.0, 900.0),
        tolerance_px=50.0,
        flower_tolerance_px=30.0,
        flower=None,
        flower_point=None,
        stand_clear_px=None,
        merged_steps=(),
        summary=lambda: {},
    )

    class _Harness(RouteMixin):
        def __init__(self):
            self.cfg = cfg
            self._single = SinglePlatformPatrol(plan, cfg, 10.0)
            self.core = SimpleNamespace(motion=SimpleNamespace(graph=SimpleNamespace(platforms={15: plat})))
            self.caster = SimpleNamespace(holding=False, _held_since=None, waiting_cast_cooldown=lambda now: False)
            self.worker = None
            self._owner = None
            self._action_kind = None
            self._hurt = {2: 10.0}
            self._hurt_out_since = {}
            self._hurt_step_at = -1e9
            self._hurt_step_targets = frozenset()
            self._flower_urgent = False
            self._walk_retry_at = 0.0
            self._sweep_hold_until = None
            self._sweep_kind = None
            self._hurt_skip_last_reason = ''
            self._hurt_skip_log_at = -1e9
            self.events = []
            self.submitted = []
            self.cancelled = []

        def _spawn_contact_tick(self, perception, now):
            pass

        def _patrol_on_route(self, pid, x):
            return pid == 15

        def _merged_step_watch(self, on_step, pid, x, now):
            pass

        def _flower_tick(self, now, x, on_platform):
            return False

        def _wave_tick(self, perception, now, single, dead):
            return False

        def _chase_zone_view(self, single, pid, x):
            return None

        def _record(self, event):
            self.events.append(event)

        def _submit(self, action, owner, now):
            self.submitted.append((action, owner, now))
            self.worker = SimpleNamespace(is_alive=lambda: True)
            self._owner = owner
            self._action_kind = action.kind

        def _cancel_action(self, reason):
            self.cancelled.append(reason)
            self.worker = None
            self._owner = None
            self._action_kind = None

    h = _Harness()
    m_in = _mob(1, x=320, y=81, in_range=True)
    m_out = _mob(2, x=-50, y=81, in_range=False)

    # First tick at t=10.0: records _hurt_out_since[2] = 10.0 and sampled need in [0.55, 1.10]s
    p1 = perception([m_in, m_out], pid=15, x=200)
    assert h._anchor_tick(p1, 10.0, [m_in]) is True
    assert h._hurt_out_since[2] == 10.0 and h.submitted == []
    assert 0.55 <= h._hurt_out_need[2] <= 1.10

    # Tick at t=11.15 (>= upper bound 1.10s): dispatches hurt_step_in toward m2 while m1 is still in_range
    p2 = perception([m_in, m_out], pid=15, x=200)
    assert h._anchor_tick(p2, 11.15, [m_in]) is False
    assert len(h.submitted) == 1
    action, owner, _ = h.submitted[0]
    assert owner == 'hurt_step_in' and action.kind == 'walk' and action.x < 200.0
    assert any(e.get('kind') == 'hurt_step_in' and e.get('targets') == [2] for e in h.events)

    # Early stop once m2 re-enters box within reach - stop_margin (<= 180px from player)
    m_cap = _mob(2, x=-50, y=81, in_range=True)
    p3 = perception([m_in, m_cap], pid=15, x=120)
    h._anchor_tick(p3, 11.5, [m_in, m_cap])
    assert h.cancelled == ['hurt_step_engaged']
    assert 2 not in h._hurt_out_since


def test_hurt_step_in_jitters_goal_x_safely():
    cfg = _ice_cfg()
    plat = _plat()
    m_in = _mob(1, x=320, y=81, in_range=True)
    m_out = _mob(2, x=-50, y=81, in_range=False)
    p = perception([m_in, m_out], x=200)
    goals = []
    for _ in range(30):
        plan = plan_hurt_step_in(
            p, plat, (-400.0, 900.0), cfg, now=10.8, hurt={2}, hurt_out_since={2: 10.0},
        )
        assert plan is not None
        assert 30.0 <= abs(plan.goal_x - 200.0) <= 180.0
        assert abs(plan.goal_x - (-50.0)) <= 200.0 - 35.0
        goals.append(plan.goal_x)
    assert len(set(goals)) > 5
