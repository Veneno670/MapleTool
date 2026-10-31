from types import SimpleNamespace

from src.combat.control.actions import ActionMixin
from src.combat.recovery_clear import RecoveryClear


def test_action_timeout_excludes_recovery_clear_time():
    # 10-31：20s 导航时限里清怪占了 8.9s，刚到 P22 就超时
    clock = [100.]
    clear = RecoveryClear.__new__(RecoveryClear)
    clear.clock = lambda: clock[0]
    clear.spent_s, clear._busy_since = 6.4, None
    loop = SimpleNamespace(_action_started=80., _action_clear=clear)
    assert ActionMixin._action_elapsed(loop, 100.) == 20.-6.4
    clear._busy_since = 97.5            # 正在清怪，已 2.5s
    assert abs(ActionMixin._action_elapsed(loop, 100.)-(20.-6.4-2.5)) < 1e-9
    assert clear.busy_s() == 6.4+2.5
    assert ActionMixin._action_elapsed(SimpleNamespace(_action_started=80., _action_clear=None), 100.) == 20.


def _loop(pose, active=(), started=0., timeout=20.):
    from src.combat.control.recovery import RecoveryMixin
    from src.common.config import load_config
    loop = SimpleNamespace(cfg=load_config(), _get_pose=lambda: pose, _action_started=started,
                           _action_timeout=timeout, _action_clear=None,
                           core=SimpleNamespace(motion=SimpleNamespace(graph=object(), walk_speed=100.),
                                                driver=SimpleNamespace(active=set(active))))
    loop._action_elapsed = lambda now: ActionMixin._action_elapsed(loop, now)
    loop._route_timeout = lambda pid, x: RecoveryMixin._route_timeout(loop, pid, x)
    loop._defer_timeout_on_rope = lambda now: RecoveryMixin._defer_timeout_on_rope(loop, now)
    return loop


def test_navigate_timeout_scales_with_route_plan(monkeypatch):
    # 10-31：P28→P18 预计 12.4s，固定 20s 在 P17 被砍断
    import src.topology.planner as planner
    monkeypatch.setattr(planner, 'find_path', lambda *a, **k: SimpleNamespace(total_time=12.4))
    pose = SimpleNamespace(ok=True, platform_id=28, x=-179., rope_id=None)
    assert abs(_loop(pose)._route_timeout(18, -77.5) - (12.4*2.5+5)) < 1e-9
    monkeypatch.setattr(planner, 'find_path', lambda *a, **k: None)
    assert _loop(pose)._route_timeout(18, -77.5) == 0.
    assert _loop(SimpleNamespace(ok=False, platform_id=None, x=None, rope_id=None))._route_timeout(18, 0.) == 0.


def test_timeout_is_deferred_while_climbing_but_not_forever():
    on_rope = SimpleNamespace(ok=True, platform_id=None, x=438., rope_id=3)
    ground = SimpleNamespace(ok=True, platform_id=21, x=438., rope_id=None)
    assert _loop(on_rope)._defer_timeout_on_rope(21.)
    assert _loop(None, active={'up'})._defer_timeout_on_rope(21.)      # 定位丢失但还按着↑
    assert not _loop(on_rope)._defer_timeout_on_rope(28.5)             # 宽限 climb_timeout=8s 用完
    assert not _loop(ground)._defer_timeout_on_rope(21.)
