from types import SimpleNamespace

from src.perception.attack_inset import AttackInset
from src.player.contract import SelfObservation


def pose(x=100., y=-397., ok=True):
    return SimpleNamespace(ok=ok, x=x, feet_y=y)


def lost(ts, last_seen, error=(40., 40.)):
    return SelfObservation(ts, 1, 'locked', False, 'none', 'estimated', feet_screen=(600., 400.),
                           feet_world=(100., -397.), error_screen=error, last_seen_ts=last_seen, last_strong_ts=last_seen)


def seen(ts, strong=True):
    return SelfObservation(ts, 1, 'locked', True, 'strong' if strong else 'weak', 'visual', feet_screen=(600., 400.),
                           feet_world=(100., -397.), error_screen=(0., 0.) if strong else (6., 6.),
                           last_seen_ts=ts, last_strong_ts=ts)


def test_strong_weak_and_unusable_keep_previous_behaviour():
    inset = AttackInset()
    assert inset.error(seen(1.), 1.) == (None, 'strong')
    assert inset.error(seen(1., strong=False), 1.) == ((6., 6.), 'weak')
    unusable = SelfObservation(1., 1, 'lost', False, 'none', 'unusable', reason='not_found')
    assert inset.error(unusable, 1.) == (None, 'unusable')


def test_lost_while_settled_uses_small_inset_that_does_not_grow_with_time():
    inset = AttackInset()
    inset.observe(0., ['right'], pose(90.))
    inset.observe(.1, [], pose(100.))                       # 最后一次在动：0.1
    for ts in (1.5, 2.0, 2.9):                               # 停稳 >1s 后在 1.4 看不见，之后一直看不见
        inset.observe(ts, ['attack'], pose(100.))
        assert inset.error(lost(ts, 1.4, error=(40. + 30*ts, 40.)), ts) == ((6., 4.), 'settled')
    inset.observe(3.6, ['attack'], pose(100.))
    assert inset.error(lost(3.6, 1.4), 3.6) == ((20., 4.), 'long_lost')   # 看不见超过 2s：保守一档


def test_lost_right_after_stopping_and_while_moving():
    inset = AttackInset()
    inset.observe(0., ['right'], pose(90.))
    inset.observe(.5, ['right'], pose(100.))
    inset.observe(.8, ['attack'], pose(100.))
    assert inset.error(lost(.8, .7), .8) == ((20., 4.), 'moving')         # 0.5 才松键：1s 内算在动
    inset.observe(1.8, ['attack'], pose(100.))
    assert inset.error(lost(1.8, .7), 1.8) == ((10., 4.), 'just_stopped')  # 停下 0.2s 就看不见
    inset.observe(2.0, [], pose(140.))                                   # 被撞退：小地图位置变了
    assert inset.error(lost(2.0, .7), 2.0) == ((20., 4.), 'moving')


def test_never_wider_than_raw_error_and_can_be_disabled():
    inset = AttackInset()
    inset.observe(5., [], pose())
    assert inset.error(lost(5., 4.9, error=(3., 2.)), 5.) == ((3., 2.), 'settled')
    off = AttackInset({'enabled': False})
    assert off.error(lost(5., 4.9, error=(55., 60.)), 5.) == ((55., 60.), 'raw')


def test_minimap_jitter_below_threshold_is_not_motion():
    inset = AttackInset()
    inset.observe(0., [], pose(100.))
    inset.observe(3., [], pose(100.6))
    assert inset.error(lost(3., 2.9), 3.) == ((6., 4.), 'settled')


def test_engine_and_combat_view_use_the_capped_inset(tmp_path):
    from src.combat.view import view_rect
    from tests.perception.test_perception_engine import engine, observation, FakeSelfTracker, config

    class Lost(FakeSelfTracker):
        def update(self, frame, pose, context, ts, frame_id, mob_boxes=(), keys=()):
            return SelfObservation(ts, frame_id, 'locked', False, 'none', 'estimated', feet_screen=self.feet,
                                   feet_world=self.world, error_screen=(80., 80.), last_seen_ts=ts - 1.5,
                                   last_strong_ts=ts - 1.5, reason='occluded_estimated')
    e = engine(tmp_path, Lost())
    snapshot = e.process(observation(10.))
    assert snapshot.attack.error_world == (6., 4.) and snapshot.attack.inset_reason == 'settled'
    assert snapshot.self_obs.error_screen == (80., 80.)          # 人物识别自己的误差不变（他人排除、画面误差框照旧）
    brief = snapshot.brief(now=10.)
    cfg = {'perception': {**config()['perception'], 'screen_to_world': 1., 'exclude': []}}
    cfg['perception']['mobs'] = {**cfg['perception']['mobs'], 'search_box': [0, 0, 400, 400]}
    rect = view_rect({**brief, 'pose': {'ok': True}}, cfg)
    wide = view_rect({**brief, 'pose': {'ok': True}, 'attack': {}}, cfg)   # 没有出手缩量时退回原始误差
    assert rect.x1 - rect.x0 == 400 - 2*6 and wide.x1 - wide.x0 == 400 - 2*80
