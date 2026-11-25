from src.common.config import load_config
from src.perception.mobs import MobDetection
from src.combat.targeting import live_mobs, coverage_at
from src.combat.sweep.skills import sweep_cast_view
from src.combat.cast import CastController
from tests.combat.test_combat import Driver
from tests.perception.test_perception_engine import engine, observation


def test_flower_wait_survives_missed_frame_and_restarts_after_expiry(tmp_path):
    e = engine(tmp_path)
    cfg = load_config()
    e.runtime_cfg['bot'] = {'map_id': '200060000'}
    e.cfg['spawn_wait_ms'] = {'200060000': {'4130104': 300}}
    action = ['stand']
    e.mobs.detect = lambda f, t: [MobDetection('4130104', (110, 30, 20, 30), .9, action[0], t)]
    first = e.process(observation(1)).brief(now=1)
    m = first['mobs'][0]
    assert m['first_seen'] == 1 and not m['attack_ready'] and not m['in_range']
    assert not live_mobs(first)
    assert not coverage_at([m], 100, 200, cfg['skills']['thunderbolt'], 0)
    first['pose'].update(platform=1, rope=None, grounded=True)
    view = sweep_cast_view(first, cfg)
    assert not CastController(Driver(), cfg, wait=lambda _: False).cast(view)['ok']
    cfg['skills']['thunderbolt']['needs_facing'] = True
    assert not CastController(Driver(), cfg, wait=lambda _: False).cast(view, 'right')['ok']
    assert not e.process(observation(1.2), detect_mobs=False).mobs[0].attack_ready
    ready = e.process(observation(1.3)).brief(now=1.3)
    assert ready['mobs'][0]['attack_ready'] and ready['mobs'][0]['in_range']
    assert ready['mobs'][0]['track_id'] == m['track_id']
    # A brief missing detection retains the original birth timestamp.
    assert e.process(observation(1.4), detect_mobs=False).mobs[0].first_seen == 1
    assert e.process(observation(1.5)).mobs[0].attack_ready
    # 死亡动作只算迹象，怪消失满 death_vanish_s（0.5s）才确认；确认后 death_hold_s（1s）内不复活，之后原处再出现才算新刷的怪
    action[0] = 'die1'
    e.process(observation(1.6))
    assert e.process(observation(2.1), detect_mobs=False).mobs[0].action == 'die1'
    action[0] = 'stand'
    respawn = e.process(observation(3.2)).mobs[0]
    assert respawn.first_seen == 3.2 and not respawn.attack_ready
    expired = e.process(observation(4.0)).mobs[0]
    assert expired.track_id != m['track_id'] and not expired.attack_ready
    # The same monster on another map has no added delay.
    e.runtime_cfg['bot']['map_id'] = 'other'
    e.tracker.reset()
    assert e.process(observation(4.6)).mobs[0].attack_ready


def test_other_monsters_remain_ready_on_trial_map(tmp_path):
    e = engine(tmp_path)
    e.runtime_cfg['bot'] = {'map_id': '200060000'}
    e.cfg['spawn_wait_ms'] = {'200060000': {'4130104': 300}}
    assert e.process(observation()).mobs[0].attack_ready


def test_client_regen_wait_is_opt_in_and_explicit_values_win(tmp_path):
    e = engine(tmp_path)
    e.runtime_cfg['bot'] = {'map_id': '200060000'}
    e.mobs.detect = lambda f, t: [MobDetection('4130102', (110, 30, 20, 30), .9, 'stand', t)]
    assert e.process(observation(1)).mobs[0].attack_ready          # 默认不等待
    e2 = engine(tmp_path)
    e2.runtime_cfg['bot'] = {'map_id': '200060000'}
    e2.cfg['spawn_wait_client'] = True
    e2.mobs.detect = lambda f, t: [MobDetection('4130102', (110, 30, 20, 30), .9, 'stand', t)]
    assert not e2.process(observation(1)).mobs[0].attack_ready     # 食人花 regen 850ms
    assert not e2.process(observation(1.4)).mobs[0].attack_ready
    assert not e2.process(observation(1.8)).mobs[0].attack_ready
    assert e2.process(observation(1.9)).mobs[0].attack_ready
