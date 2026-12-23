"""冰咆哮 ±21px 推拉面向优化、悬崖防吸怪与跨类别高重叠去重单元测试。"""
from __future__ import annotations

from copy import deepcopy

from src.combat.facing_push import choose_push_facing
from src.common.config import load_config
from src.perception.mob_yolo import MobDetection, _suppress_cross_class_dups
from src.topology.model import Foothold, Platform
from tests.combat.test_combat import mob as base_mob, perception as base_perception


def _cfg_ice():
    cfg = load_config()
    cfg['combat']['skill'] = 'wz_2211002'
    cfg['skills']['wz_2211002'] = dict(
        deepcopy(cfg['skills']['thunderbolt']),
        skill_id=2211002,
        needs_facing=False,
        range={'lt': [-200.0, -150.0], 'rb': [200.0, 150.0]},
    )
    return cfg


def _plat(x0=3300.0, x1=3900.0, y=200.0):
    return Platform(13, [Foothold(13, 0, 0, x0, y, x1, y, 0, 0)])


def _m(tid, x, mob_id='8140500', y=200.0, in_range=True):
    return dict(
        base_mob(tid, x=x, in_range=in_range),
        mob_id=mob_id,
        world=(float(x), float(y)),
        world_bbox=(float(x) - 45.0, float(y) - 80.0, 90.0, 80.0),
    )


ATTACKS = {
    '8140500': {'ranged': True, 'max_range_px': 300.0},
    '7130001': {'ranged': True, 'max_range_px': 220.0},
    '4230108': {'ranged': False, 'max_range_px': 0.0},
}


def test_cliff_protection_forbids_sucking_interior_mob_into_cliff_edge():
    """复现 01:52:47 事故：人在左悬崖边（3311）且面朝左，右边 3400 有怪时，必须立刻转向右把怪往内侧推开。"""
    cfg = _cfg_ice()
    p = base_perception([_m(1, 3400.0)], x=3311.0)
    p['pose'].update(feet_y=200.0, platform=13)
    hazards = {'left': 'cliff', 'right': 'wall'}

    dec = choose_push_facing(p, _plat(), hazards, 'left', cfg, mob_attacks=ATTACKS, holding=True)
    assert dec is not None
    assert dec.direction == 'right'
    assert dec.reason == 'cliff_protect'
    assert dec.urgent is True

    # 已经面向右（安全内侧）时不再转身
    assert choose_push_facing(p, _plat(), hazards, 'right', cfg, mob_attacks=ATTACKS, holding=True) is None


def test_outer_ranged_mob_turns_back_to_pull_into_sweet_spot():
    """火焰猎犬在左侧 180px 外缘且当前面朝左（再打一发推到 201px 脱框），自动转身朝右把它拉进腹地。"""
    cfg = _cfg_ice()
    p = base_perception([_m(1, 3393.0)], x=3573.0)
    p['pose'].update(feet_y=200.0, platform=13)
    hazards = {'left': 'cliff', 'right': 'wall'}

    dec = choose_push_facing(p, _plat(), hazards, 'left', cfg, mob_attacks=ATTACKS, holding=True)
    assert dec is not None
    assert dec.direction == 'right'
    assert dec.reason == 'keep_ranged_in'


def test_close_back_mob_turns_toward_it_to_avoid_face_suck_bump():
    """火焰猎犬在右侧 85px，若面朝左会把它吸到 64px (<78px) 贴脸撞飞；自动转身朝右推回安全距离。"""
    cfg = _cfg_ice()
    p = base_perception([_m(1, 3658.0)], x=3573.0)
    p['pose'].update(feet_y=200.0, platform=13)
    hazards = {'left': 'cliff', 'right': 'wall'}

    dec = choose_push_facing(p, _plat(), hazards, 'left', cfg, mob_attacks=ATTACKS, holding=True)
    assert dec is not None
    assert dec.direction == 'right'
    assert dec.reason == 'avoid_suck_bump'


def test_edge_pinned_mob_does_not_cause_unnecessary_turn():
    """贴在 P13 左边界 3305 的怪已无法再往左推，人在 3440（距怪 135px）面朝左时不必无谓转身。"""
    cfg = _cfg_ice()
    p = base_perception([_m(1, 3305.0)], x=3440.0)
    p['pose'].update(feet_y=200.0, platform=13)
    hazards = {'left': 'cliff', 'right': 'wall'}

    assert choose_push_facing(p, _plat(), hazards, 'left', cfg, mob_attacks=ATTACKS, holding=False) is None


def test_yolo_cross_class_dup_suppression_merges_frozen_hound_and_wolf():
    """同位置高重叠（IoU>=0.75）的火焰猎犬+猎犬双框只保留置信度更高者；大小不同的怪（火精灵+火焰猎犬）保留两者。"""
    hound = MobDetection('8140500', (100.0, 200.0, 100.0, 80.0), 0.91, 'stand', 1.0, (150.0, 280.0))
    wolf_dup = MobDetection('7130001', (102.0, 201.0, 98.0, 79.0), 0.78, 'stand', 1.0, (151.0, 280.0))
    fire_spirit = MobDetection('5100002', (120.0, 210.0, 46.0, 58.0), 0.88, 'stand', 1.0, (143.0, 268.0))

    kept = _suppress_cross_class_dups([wolf_dup, hound, fire_spirit])
    ids = [d.mob_id for d in kept]
    assert '8140500' in ids and '5100002' in ids and '7130001' not in ids


def test_turn_humanization_timings_follow_right_skewed_lognormal():
    """转身全链路所有时间参数（点按方向、松方向→按技能、冷却、最短按住）均须满足严格偏右对数正态分布。"""
    import random
    import statistics
    from src.input.humanize import HoldSampler

    cfg = load_config()
    holds = cfg['input']['humanize']['holds_ms']
    pf = cfg['combat']['push_facing']

    # 1. 输入层按键时长与间隔：facing / action_gap / direction_reverse_gap / attack_repress
    input_sampler = HoldSampler({k: holds[k] for k in ('facing', 'action_gap', 'direction_reverse_gap', 'attack_repress')},
                                sigma=cfg['input']['humanize']['sigma'], rng=random.Random(42))
    for key in ('facing', 'action_gap', 'direction_reverse_gap', 'attack_repress'):
        lo, med, hi = holds[key]
        samples = [input_sampler.ms(key, med) for _ in range(400)]
        assert min(samples) >= lo and max(samples) <= hi
        assert lo < statistics.median(samples) < hi
        assert (hi - med) > (med - lo)                       # 配置区间本身右偏
        assert statistics.mean(samples) > statistics.median(samples)  # 实抽样本均值 > 中位（典型右偏长尾）

    # 2. 决策层转身冷却与最短按住
    dec_ranges = {
        'turn_cd': tuple(v * 1000.0 for v in pf['turn_cooldown_range_s']),
        'hold_turn_cd': tuple(v * 1000.0 for v in pf['hold_turn_cooldown_range_s']),
        'hold_min': tuple(v * 1000.0 for v in pf['hold_min_range_s']),
        'urgent_hold_min': tuple(v * 1000.0 for v in pf['urgent_hold_min_range_s']),
        'urgent_turn_cd': tuple(v * 1000.0 for v in pf['urgent_turn_cooldown_range_s']),
    }
    dec_sampler = HoldSampler(dec_ranges, sigma=0.5, rng=random.Random(99))
    for key, (lo, med, hi) in dec_ranges.items():
        samples = [dec_sampler.ms(key, med) for _ in range(400)]
        assert min(samples) >= lo and max(samples) <= hi
        assert (hi - med) > (med - lo)
        assert statistics.mean(samples) > statistics.median(samples)


def test_non_cliff_multi_suck_bump_is_not_urgent_and_short_range_edge_does_not_break_hold():
    """非悬崖双怪防吸撞不应误判 urgent；短手近战怪挂边或濒死不应中途打断连发。"""
    cfg = _cfg_ice()
    attacks = {
        **ATTACKS,
        '5150001': {'ranged': True, 'max_range_px': 60.0},
    }
    hazards = {'left': 'wall', 'right': 'wall'}

    # 1. 无悬崖平台上两只背后贴脸怪（gain > 900）：仍建议转身，但 urgent 必须为 False（仅悬崖救命才急切打断）
    p_two = base_perception([_m(1, 3620.0, '5150001'), _m(2, 3630.0, '5150001')], x=3573.0)
    p_two['pose'].update(feet_y=200.0, platform=13)
    dec = choose_push_facing(p_two, _plat(), hazards, 'left', cfg, mob_attacks=attacks, holding=True)
    assert dec is not None
    assert dec.reason == 'avoid_suck_bump'
    assert dec.urgent is False

    # 2. 单只短手怪在技能边（185px，再打推到 206px）：按住连打中不中断（180 < hold_threshold=380）
    short_edge = dict(_m(3, 3388.0, '5150001'), hp_ratio=0.7)
    p_edge = base_perception([short_edge], x=3573.0)
    p_edge['pose'].update(feet_y=200.0, platform=13)
    assert choose_push_facing(p_edge, _plat(), hazards, 'left', cfg, mob_attacks=attacks, holding=True, hurt=frozenset({3})) is None

    # 3. 短手残血怪濒死（hp_ratio <= 0.30）：连起手也不必专门转身
    near_dead = dict(_m(4, 3388.0, '5150001'), hp_ratio=0.25)
    p_dead = base_perception([near_dead], x=3573.0)
    p_dead['pose'].update(feet_y=200.0, platform=13)
    assert choose_push_facing(p_dead, _plat(), hazards, 'left', cfg, mob_attacks=attacks, holding=False, hurt=frozenset({4})) is None


def test_pre_cast_facing_waits_non_blocking_instead_of_sleeping_inside_cast():
    """出招前转身遇到施法收招锁移动时必须非阻塞返回 facing_wait 并挂接唤醒，不得在主循环里硬睡 500ms。"""
    from src.combat.cast import CastController
    from src.input.input_driver import InputDriver

    class DummyBackend:
        def __init__(self):
            self.sent = []
        def send(self, key, down):
            self.sent.append((key, down))

    now = [10.0]
    slept = []
    cfg = _cfg_ice()
    cfg['combat']['attack_reaction'] = {'enabled': False}
    driver = InputDriver(
        {'left': 'LEFT', 'right': 'RIGHT', 'up': 'UP', 'down': 'DOWN',
         'jump': 'ALT', 'attack': 'A', 'teleport': 'SPACE'},
        DummyBackend(),
        gate=lambda: True,
        exclusive=True,
        clock=lambda: now[0],
        sleep=lambda dt: (slept.append(dt), now.__setitem__(0, now[0] + dt)),
    )
    driver.facing = 'right'
    driver.hold_movement_until(10.45)

    caster = CastController(
        driver, cfg,
        clock=lambda: now[0],
        wait=lambda dt: (slept.append(dt), now.__setitem__(0, now[0] + dt), False)[2],
    )
    p = base_perception([_m(1, 3500.0)], x=3573.0)
    p['pose'].update(feet_y=200.0, platform=13)

    res = caster.cast(p, preferred_facing='left')
    assert res == {'ok': False, 'reason': 'facing_wait'}
    assert slept == []
    assert caster.facing_ready_at == 10.45
    assert caster.next_wakeup_at() == 10.45
    assert caster.waiting_cast_cooldown(10.10) is True
    assert driver.active == set()

    # 到点后再出手：直接点按左转并按下攻击键，清空 facing_ready_at
    now[0] = 10.46
    res2 = caster.cast(p, preferred_facing='left')
    assert res2['ok'] is True
    assert caster.facing_ready_at is None
    assert driver.facing == 'left'
    assert 'attack' in driver.active


def test_driver_effective_facing_prefers_confirmed_visual_facing():
    """方向键被游戏后摇吞掉后，画面确认朝向（晚于按键变化 0.35s）应覆盖按键朝向。"""
    from src.input.input_driver import InputDriver

    class DummyBackend:
        def send(self, key, down):
            pass

    now = [20.0]
    driver = InputDriver(
        {'left': 'LEFT', 'right': 'RIGHT', 'attack': 'A'},
        DummyBackend(),
        gate=lambda: True,
        exclusive=True,
        clock=lambda: now[0],
        sleep=lambda dt: None,
    )
    driver.facing = 'left'
    driver.facing_changed_at = 20.0
    driver.visual_facing = 'right'
    driver.visual_facing_at = 20.10
    assert driver.effective_facing() == 'left'   # 刚变向 0.1s 内仍信按键

    driver.visual_facing_at = 20.40
    assert driver.effective_facing() == 'right'  # 0.35s 后画面仍朝右，采信真实画面朝向


def test_pending_push_facing_drops_when_mob_gone_and_non_urgent_skips_during_recovery(tmp_path):
    """hold_release 挂起的转身若下一帧怪已消失须放弃；常规起手在后摇锁移动中不强行卡转身。"""
    import time
    from tests.combat.test_combat_sweep import scene, frame

    loop, core = scene(tmp_path)
    try:
        loop.cfg['combat']['skill'] = 'wz_2211002'
        loop.cfg['skills']['wz_2211002'] = dict(
            deepcopy(loop.cfg['skills']['thunderbolt']),
            skill_id=2211002,
            needs_facing=False,
            range={'lt': [-200.0, -150.0], 'rb': [200.0, 150.0]},
        )
        t = time.perf_counter()
        # 1. 挂起的转身在空怪帧上必须自动清空，不再盲目执行陈旧转身
        loop._pending_push_facing = ('left', t + 1.5, 'avoid_suck_bump', 650.0)
        core.driver.facing = 'right'
        frame(core, t, [])
        assert loop._choose_push_facing(core.snapshot, t, holding=False) == (None, None)
        assert loop._pending_push_facing is None

        # 2. 常规起手转身在施法收招锁移动期间跳过（非悬崖急切），避免卡后摇被吞或拖慢出手
        core.driver.movement_hold_remaining = lambda: 0.35
        close_behind = dict(base_mob(5, x=50.0, in_range=True), world=(50.0, 200.0))
        frame(core, t + 0.1, [close_behind], x=100.0)
        assert loop._choose_push_facing(core.snapshot, t + 0.1, holding=False) == (None, None)
    finally:
        loop.stop_session()
