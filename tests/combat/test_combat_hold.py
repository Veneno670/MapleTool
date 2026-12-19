"""Hold input lifecycle; no live game input or assumed repeated spell count."""
import time

import pytest

from src.combat.cast import CastController
from src.combat.models import CombatAction
from src.common.config import load_config
from tests.combat.test_combat import Driver, mob, perception
from tests.combat.test_combat_sweep import scene, frame, finish
from tests.combat.test_combat_integration import sweep_loop


def test_chase_teleport_gap_is_sampled_once_per_attack_release():
    import random
    from src.input.humanize import HoldSampler

    driver = Driver()
    cfg = load_config()
    driver.holds = HoldSampler({'cast_to_teleport': [80, 100, 160]}, rng=random.Random(7))
    caster = CastController(driver, cfg, clock=lambda: 1.)
    gaps = []
    for _ in range(20):
        assert caster.cast(perception([mob()]))['ok']
        caster.release()
        deadline = caster.chase_teleport_not_before
        caster.release()  # 已经松开，派发追怪时再次清键应沿用先前的时刻。
        assert caster.chase_teleport_not_before == deadline
        gaps.append(round((deadline - 1.) * 1000, 3))
    assert min(gaps) >= 80 and max(gaps) <= 160
    assert min(gaps) < 100 < max(gaps)


def test_one_keydown_across_ticks_and_target_id_changes():
    driver = Driver()
    caster = CastController(driver, load_config(), wait=lambda _: pytest.fail('hold must not sleep'))
    assert caster.cast(perception([mob()]))['ok']
    for i in range(2, 20):
        p = perception([mob(i)])
        caster.maintain(p)
        assert not caster.cast(p)['ok']
        assert driver.active == {'attack'}
    assert driver.downs == ['attack']
    caster.maintain(perception([mob(action='die1')]))
    assert not driver.active
    assert caster.cast(perception([mob(20)]))['ok']  # No estimated cooldown after release.


@pytest.mark.parametrize('reason', ['empty', 'stale', 'rope', 'outside', 'error'])
def test_hold_releases_on_invalid_target_or_pose(reason):
    driver = Driver()
    caster = CastController(driver, load_config())
    p = perception([mob()])
    assert caster.cast(p)['ok']
    if reason == 'empty': p['mobs'] = []
    if reason == 'stale': p['stale'] = True
    if reason == 'airborne': p['pose']['grounded'] = False
    if reason == 'rope': p['pose']['rope'] = 1
    if reason == 'outside': p['mobs'][0]['in_range'] = False
    if reason == 'error': p['error'] = 'detector failed'
    caster.maintain(p)
    assert not driver.active
    # 松键原因记进 cast_release（11-25：打不死一击时松键偏多，要分清是没目标还是不在地面等）
    assert caster.last_release_reason == {'rope': 'cannot_attack'}.get(reason, 'no_target')


def test_short_knockback_keeps_the_skill_held_then_releases_if_still_airborne():
    """被怪撞得击退小跳：knockback_hold_s 内不松键，落地接着放；离地太久才松（11-25：不能出手的松键大多是这种）。"""
    now = [0.]
    driver = Driver()
    caster = CastController(driver, load_config(), clock=lambda: now[0])
    p = perception([mob()])
    assert caster.cast(p)['ok']
    air = perception([mob()]); air['pose']['grounded'] = False
    for t in (.1, .3):
        now[0] = t; caster.maintain(air)
        assert driver.active == {'attack'}
    now[0] = .4; caster.maintain(perception([mob()]))       # 落地：接着按
    assert driver.active == {'attack'}
    for t in (.5, .8, 1.01):
        now[0] = t; caster.maintain(air)
    assert not driver.active and caster.last_release_reason == 'cannot_attack'


def test_hit_suspect_mob_keeps_the_skill_held():
    """有死亡迹象但还在画面里的怪（hit_suspect）是活怪：不松键。"""
    driver = Driver()
    caster = CastController(driver, load_config())
    assert caster.cast(perception([mob()]))['ok']
    caster.maintain(perception([mob(action='hit_suspect')]))
    assert driver.active == {'attack'}


def test_empty_hp_bar_releases_the_held_skill_before_death_is_confirmed():
    """11-29：头顶已清空血条的怪不再按住技能（等它消失才确认会多放一次冰咆哮），也不为它重新出手。"""
    driver = Driver()
    caster = CastController(driver, load_config())
    assert caster.cast(perception([mob()]))['ok']
    empty = dict(mob(action='hit_suspect'), hp_empty=True)
    caster.maintain(perception([empty]))
    assert not driver.active and caster.last_release_reason == 'no_target'
    assert not caster.cast(perception([empty]))['ok']
    # 另一只活怪还在框里：照常按住
    assert caster.cast(perception([mob(), dict(mob(i=2), hp_empty=True)]))['ok']
    caster.maintain(perception([mob(), dict(mob(i=2), hp_empty=True)]))
    assert driver.active == {'attack'}


def test_empty_hp_bar_release_can_be_turned_off():
    cfg = load_config()
    cfg['combat']['release_on_empty_bar'] = False
    driver = Driver()
    caster = CastController(driver, cfg)
    assert caster.cast(perception([mob()]))['ok']
    caster.maintain(perception([dict(mob(action='hit_suspect'), hp_empty=True)]))
    assert driver.active == {'attack'}


def test_should_wait_min_hold_defers_walk_cut_and_sets_wakeup():
    """12-18：吃花/常规走位切打断攻击键前，未满 attack_min 时先推迟并挂接唤醒，杜绝 0~45ms 超短按。"""
    import random
    from src.input.humanize import HoldSampler

    now = [10.0]
    driver = Driver()
    driver.holds = HoldSampler({'attack_min': [60, 80, 130]}, rng=random.Random(5))
    caster = CastController(driver, load_config(), clock=lambda: now[0])
    assert caster.cast(perception([mob()]))['ok']
    now[0] = 10.02
    assert caster.should_wait_min_hold(now[0]) is True
    assert caster.next_wakeup_at() is not None and 10.06 <= caster.next_wakeup_at() <= 10.13
    now[0] = 10.15
    assert caster.should_wait_min_hold(now[0]) is False
    assert caster.min_hold_ready_at is None


@pytest.mark.parametrize('block', ['empty', 'stale', 'airborne', 'focus', 'pause', 'stop'])
def test_sweep_loop_releases_held_key(tmp_path, block):
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    t = time.perf_counter()
    frame(core, t, [mob()])
    loop.tick(t)
    assert core.driver.active == {'attack'}
    frame(core, t+.2, [] if block == 'empty' else [mob()])
    if block == 'stale': core.snapshot['stale'] = True
    if block == 'airborne': core.snapshot['pose']['grounded'] = False
    if block == 'focus': core.foreground = False
    if block == 'pause': loop.pause('test')
    if block == 'stop': loop.stop_session()
    loop.tick(t+.2)
    if block == 'airborne':
        # 短暂离地（被撞击退）先不松：knockback_hold_s 后仍离地才松
        assert 'attack' in core.driver.active
        loop.caster._airborne_since -= 1.
        frame(core, t+.4, [mob()]); core.snapshot['pose']['grounded'] = False
        loop.tick(t+.4)
    assert 'attack' not in core.driver.active
    loop.stop_session()


def test_worker_completion_preserves_hold_and_navigation_releases(tmp_path, monkeypatch):
    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', lambda *a, **kw: True)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    loop.caster.ground_guard = lambda: True   # 本测试只关心动作收尾不松开按住的攻击键
    core.snapshot = perception([mob()], ts=time.perf_counter())
    try:
        # 全地图巡逻在决策线程直接施法；按住模式下攻击键保持按下。
        assert loop.caster.cast(core.snapshot)['ok']
        assert core.driver.active == {'attack'} and loop.caster.holding
        # 11-08 按手动习惯：起步前先松开技能键（不再按着技能走）。
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert 'attack' not in core.driver.active and not loop.caster.holding
        loop.worker.join(2)
        loop._poll_worker(time.perf_counter())
        assert loop.caster.cast(core.snapshot)['ok'] and core.driver.active == {'attack'}
        loop._submit(CombatAction('navigate', 2, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert 'attack' not in core.driver.active
        loop.worker.join(2)
    finally:
        loop.stop_session()


def test_release_waits_for_the_current_cast_animation():
    class Recorder(Driver):
        def __init__(self):
            super().__init__()
            self.until = []

        def hold_movement_until(self, t):
            self.until.append(t)

    driver, now = Recorder(), [10.0]
    cfg = load_config()
    cfg['combat']['cast_recovery_ms'] = 500
    caster = CastController(driver, cfg, clock=lambda: now[0])
    assert caster.cast(perception([mob()]))['ok']
    now[0] = 11.2                          # 按住 1.2s：第 3 次动作从 11.0 开始，做到 11.5
    caster.release()
    assert driver.until == [pytest.approx(11.5)]


def test_walk_cast_stop_keeps_skill_held_and_releases_direction(tmp_path, monkeypatch):
    import threading
    from src.motion.base import MotionAborted
    started = threading.Event()

    def walk(motion, *a, **kw):
        core.driver.key_down("left")
        started.set()
        while not loop._action_cancel.is_set():
            time.sleep(.005)
        core.driver.key_up("left")
        raise MotionAborted('急停')

    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', walk)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    loop.caster.ground_guard = lambda: True
    core.motion.walk_to_x = lambda *a, **kw: walk(core.motion)
    core.snapshot = perception([mob()], ts=time.perf_counter())
    try:
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        assert started.wait(2), loop._result
        assert loop.caster.cast(core.snapshot)['ok']        # 走着按住技能
        loop._cancel_action('sweep_attack')                 # 停步
        loop.worker.join(2)
        assert core.driver.active == {'attack'} and loop.caster.holding
    finally:
        loop.stop_session()


def test_finished_action_wakes_the_decision_loop(tmp_path, monkeypatch):
    """11-09：行走一结束就叫醒决策线程，先松再按时不用等满 0.2s 基础节拍才出手。"""
    monkeypatch.setattr('src.combat.sweep.motion.flow_walk', lambda *a, **kw: True)
    loop, core = sweep_loop(tmp_path)
    loop.start_session(True, strategy='sweep')
    core.motion.walk_to_x = lambda *a, **kw: True
    woken = []
    loop.wake = lambda: woken.append(time.perf_counter())
    try:
        loop._submit(CombatAction('walk', 1, 100, timeout_s=2), 'sweep', time.perf_counter())
        loop.worker.join(2)
        assert woken
    finally:
        loop.stop_session()


def test_mobs_in_range_while_holding_are_marked_hurt(tmp_path):
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    t = time.perf_counter()
    frame(core, t, [mob()])
    loop.tick(t)
    assert core.driver.active == {'attack'}
    frame(core, t+.2, [mob()])
    loop.tick(t+.2)
    assert mob()['track_id'] in loop._hurt


def test_attack_min_hold_and_repress_cooldown():
    import random
    from src.input.humanize import HoldSampler

    now = [10.0]
    driver = Driver()
    driver.holds = HoldSampler({'attack_min': [60, 80, 130], 'attack_repress': [90, 115, 180]},
                               rng=random.Random(11))
    caster = CastController(driver, load_config(), clock=lambda: now[0])
    assert caster.cast(perception([mob()]))['ok']
    # 刚按下 20ms 就没目标：在 attack_min 内先保持按住，避免 0~20ms 超短点按
    now[0] = 10.02
    caster.maintain(perception([]))
    assert driver.active == {'attack'} and caster.release_ready_at is not None
    now[0] = caster.release_ready_at + 0.001
    caster.maintain(perception([]))
    assert not driver.active and caster.last_release_reason == 'no_target'
    # 松开后立刻重按被 attack_repress 拦住，到点即放行
    assert not caster.ready(now[0]) and caster.repress_ready_at is not None
    assert not caster.cast(perception([mob(2)]))['ok']
    now[0] = caster.repress_ready_at + 0.001
    assert caster.cast(perception([mob(2)]))['ok']


def test_tick_upkeep_uses_sweep_cast_view_preventing_zero_ms_release_recast(tmp_path):
    """边缘怪在原始快照里 in_range=False、但 sweep_cast_view 判 True 时，同拍不得先松键再 0ms 重按。"""
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    t = time.perf_counter()
    frame(core, t, [mob()])
    loop.tick(t)
    assert core.driver.active == {'attack'}
    # 模拟边缘怪：原始感知标 in_range=False，但 world_bbox 仍在技能框内
    edge = mob(in_range=False)
    frame(core, t + .2, [edge])
    loop.tick(t + .2)
    assert core.driver.active == {'attack'}
    assert not [e for e in loop.events if e.get('kind') == 'cast_release']
    loop.stop_session()


def test_release_reaction_waits_lognormal_human_delay_from_empty_since():
    import random

    now = [10.0]
    driver = Driver()
    caster = CastController(driver, load_config(), clock=lambda: now[0])
    assert caster.release_reaction is not None
    caster.release_reaction.rng = random.Random(17)
    assert caster.cast(perception([mob()]))['ok']
    empty_p = perception([])
    empty_p['attack'] = {'empty_since': 10.5}
    now[0] = 10.52                                            # 刚空框 20ms：必须还在按住，不 29ms 超人松键
    caster.maintain(empty_p)
    assert driver.active == {'attack'}
    assert caster.release_ready_at is not None
    delay_ms = (caster.release_ready_at - 10.5) * 1000
    assert 140.0 <= delay_ms <= 295.0
    # 多次抽样确认严格遵守 140ms 工具侧下限（游戏侧 ≥180ms 红线）
    draws = [caster.release_reaction.seconds('release', 0.0) * 1000 for _ in range(200)]
    assert min(draws) >= 140.0 and max(draws) <= 295.0 and len({round(d, 1) for d in draws}) > 40
    now[0] = caster.release_ready_at - 0.001
    caster.maintain(empty_p)
    assert driver.active == {'attack'}
    now[0] = caster.release_ready_at
    caster.maintain(empty_p)
    assert not driver.active and caster.last_release_reason == 'no_target'


def test_cast_release_writes_driver_teleport_ready_at_and_respects_cast_ready_at():
    """12-04：松技能写 driver.teleport_ready_at（[300,350,440]ms）；瞬移写 driver.cast_ready_at 时 ready() 拦住并精确唤醒。"""
    import random
    from src.input.humanize import HoldSampler
    now = [20.0]
    cfg = load_config()
    driver = Driver()
    driver.holds = HoldSampler.from_cfg(cfg['input']['humanize'], rng=random.Random(23))
    caster = CastController(driver, cfg, clock=lambda: now[0])
    assert caster.cast(perception([mob()]))['ok']
    now[0] = 20.6
    caster.release('no_target')
    assert 20.90 <= driver.teleport_ready_at <= 21.04
    assert driver.last_cast_release_at == 20.6

    # 模拟刚按过瞬移：cast_ready_at 还没到点时 ready() 返回 False、waiting_cast_cooldown() 返回 True、next_wakeup_at() 指向该时刻
    driver.cast_ready_at = 21.21
    now[0] = 21.10
    assert not caster.ready(now[0])
    assert caster.waiting_cast_cooldown(now[0])
    assert caster.next_wakeup_at() == pytest.approx(21.21)
    now[0] = 21.21
    assert caster.ready(now[0])
    assert not caster.waiting_cast_cooldown(now[0])


def test_submit_and_stop_session_emit_cast_release_without_double_recording(tmp_path):
    """_submit（如 hurt_step_in）与 stop_session 松开按住技能时应记录 cast_release 且不重复记录。"""
    from src.combat.loop import CombatLoop

    loop, core = scene(tmp_path)

    t = time.perf_counter()
    frame(core, t, [mob(1, x=100)])
    loop.tick(t)
    assert loop.caster.holding is True
    assert len([e for e in loop.events if e.get('kind') == 'cast']) == 1

    # 模拟按住期间累积的计数，然后由 hurt_step_in 走步提交打断按住
    loop._hold_kills = 2
    loop._hold_min_hp = {1: 0.5}
    loop._hold_seen_ids = {1}
    loop._hold_progress_at = t + 0.2
    core.motion.walk = lambda *args, **kwargs: True
    CombatLoop._submit(loop, CombatAction('walk', 1, 160.0, timeout_s=2.0), 'hurt_step_in', t + 0.5)

    rels = [e for e in loop.events if e.get('kind') == 'cast_release']
    assert len(rels) == 1
    assert rels[0]['reason'] == 'action_hurt_step_in'
    assert rels[0]['held_s'] >= 0.49
    assert rels[0]['kills_in_hold'] == 2
    assert loop._hold_kills == 0 and loop._hold_min_hp == {} and loop._hold_seen_ids == set()

    # 下一拍 tick 不应再次重复写同一轮的 cast_release
    if loop.worker is not None:
        loop.worker.join(timeout=1.0)
    frame(core, t + 0.6, [])
    loop.tick(t + 0.6)
    assert len([e for e in loop.events if e.get('kind') == 'cast_release']) == 1

    # 结束上一拍派发的假移动 worker，再起手按住并直接 stop_session：应在 session_stop 前记录 cast_release
    if loop.worker is not None:
        finish(loop)
    frame(core, t + 1.0, [mob(2, x=100)])
    loop.tick(t + 1.0)
    assert loop.caster.holding is True
    loop.stop_session('user_stop')
    rels = [e for e in loop.events if e.get('kind') == 'cast_release']
    assert len(rels) == 2
    assert rels[-1]['reason'] == 'session_stop'
    stop_idx = next(i for i, e in enumerate(loop.events) if e.get('kind') == 'session_stop')
    rel_idx = max(i for i, e in enumerate(loop.events) if e.get('kind') == 'cast_release')
    assert rel_idx < stop_idx


def test_only_behind_release_obeys_attack_min_and_release_reaction():
    """12-18：only_behind 提前松键也要走 attack_min + release_reaction，并设置唤醒时刻，避免 0ms 微按与 10~30ms 瞬间松手。"""
    import random
    from src.input.humanize import HoldSampler

    cfg = load_config()
    cfg['combat']['attack_reaction'] = {'enabled': False}
    cfg['combat']['release_reaction'] = {'enabled': True, 'delay_ms': [140, 182, 295]}
    now = [10.0]
    drv = Driver()
    drv.holds = HoldSampler({
        'attack_min': [60, 80, 130],
        'cast_to_teleport': [300, 350, 440],
        'cast_to_reverse_teleport': [460, 520, 620],
    }, rng=random.Random(5))
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=lambda dt: None)
    caster.release_reaction.rng = random.Random(5)
    p = perception([mob()])
    assert caster.cast(p)['ok'] is True
    assert caster.holding is True

    # 仅过 15ms 怪就掉到身后：必须推迟松键，且设置 next_wakeup_at
    now[0] = 10.015
    assert caster.should_delay_behind_release(now[0], {'timestamp': 10.010, 'attack': {}}) is True
    wakeup = caster.next_wakeup_at()
    assert wakeup is not None and wakeup >= 10.010 + 0.140 - 1e-6

    # 到点后允许松开，并同时写入 reverse_teleport_ready_at (460~620ms)
    now[0] = wakeup + 0.001
    assert caster.should_delay_behind_release(now[0], {'timestamp': 10.010, 'attack': {}}) is False
    caster.release('only_behind')
    assert drv.teleport_ready_at >= now[0] + 0.300 - 1e-6
    assert drv.reverse_teleport_ready_at >= now[0] + 0.460 - 1e-6
    assert drv.reverse_teleport_ready_at <= now[0] + 0.620 + 1e-6
