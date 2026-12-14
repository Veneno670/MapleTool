"""恢复途中清怪：可控时钟/内存驱动，不连接游戏。"""
from types import SimpleNamespace as NS
import threading

import pytest

from src.combat.recovery_clear import RecoveryClear
from src.common.config import load_config
from src.motion.base import MotionAborted
from src.motion.preflight import before_ground_move, ground_preflight
from tests.combat.test_combat import Driver, mob, perception


class Scene:
    def __init__(self, mode='hold'):
        self.t = 10.
        self.cfg = load_config()
        self.cfg['combat']['attack_mode'] = mode
        self.cfg['combat']['skill'] = 'thunderbolt'
        self.cfg['skills']['thunderbolt']['action_duration_ms'] = 600
        self.driver = Driver()
        self.pose = NS(ok=True, t=self.t, x=100., raw_y=52., feet_y=100., platform_id=1,
                       rope_id=None, minimap=NS(ok=True, confidence=1., ambiguous=False,
                                               offset_from_hold=False))
        self.view = perception([mob()], ts=self.t, feet=(300., 300.))
        self.foreground = True
        self.cancelled = False
        self.update_frames = True
        self.on_wait = None
        self.core = NS(cfg=self.cfg, driver=self.driver, _gate=lambda: self.foreground,
                       perception_status=lambda: self.view, motion=NS(get_pose=lambda: self.pose))
        self.clear = RecoveryClear(self.core, self.wait, lambda: self.cancelled, clock=lambda: self.t)

    def wait(self, duration):
        self.t += duration
        if self.update_frames:
            self.pose.t = self.view['timestamp'] = self.t
        if self.on_wait:
            self.on_wait()


@pytest.mark.parametrize('mode', ['hold', 'tap'])
def test_clear_is_bounded_releases_attack_and_waits_for_skill(mode):
    s = Scene(mode)
    s.cfg['recovery']['clear_assume_kill'] = False   # 旧行为：一直等到怪死或打满上限
    assert s.clear(1)
    events = s.clear.events
    start = next(e for e in events if e['kind'] == 'recovery_clear_start')
    casts = [e for e in events if e['kind'] == 'recovery_clear_cast']
    assert casts and all(e['timestamp']-start['timestamp'] < 2. for e in casts)
    assert s.t >= casts[-1]['timestamp']+.6
    assert events[-1]['reason'] == 'time_limit' and events[-1]['casts'] == len(casts)
    assert 'jump' not in s.driver.downs and not s.driver.active


def test_no_targets_is_immediate_and_does_not_release_or_move():
    s = Scene()
    s.view['mobs'] = [mob(x=10000, in_range=False)]
    assert not s.clear(1)
    assert s.t == 10. and s.driver.downs == [] and s.clear.events == []


@pytest.mark.parametrize('problem', ['stale', 'untrusted', 'ambiguous', 'held', 'rope', 'air',
                                    'visual_conflict', 'invalid_error', 'vertical_key', 'wrong_platform'])
def test_unreliable_or_airborne_observations_never_attack(problem):
    s = Scene()
    if problem == 'stale': s.view['stale'] = True
    elif problem == 'untrusted': s.pose.minimap.confidence = .1
    elif problem == 'ambiguous': s.pose.minimap.ambiguous = True
    elif problem == 'held': s.pose.minimap.offset_from_hold = True
    elif problem == 'rope': s.pose.rope_id = 2
    elif problem == 'air': s.view['pose']['grounded'] = False
    elif problem == 'visual_conflict': s.view['self']['position'] = 'unusable'
    elif problem == 'invalid_error': s.view['attack'] = {'error_world': [-1., 0.]}
    elif problem == 'vertical_key': s.driver.active.add('up')
    elif problem == 'wrong_platform': s.view['pose']['platform'] = 2
    assert not s.clear(1) and 'attack' not in s.driver.downs


def test_landing_threat_only_counts_reachable_mobs_on_the_landing_platform():
    s = Scene()
    s.core.motion.graph = NS(platforms={1: None, 2: None})
    landing = mob(2, x=150, pid=2)
    landing.update(world=(150, 100), world_bbox=(140, 70, 20, 30))
    s.view['mobs'] = [mob(1, x=120, pid=1), landing]
    assert s.clear.landing_threat(1, (2, 100, 200))
    assert not s.clear.landing_threat(1, (2, 300, 400))        # 不在落点区间
    assert not s.clear.landing_threat(1, (3, 100, 200))        # 不在目标平台
    landing.update(world=(1000, 100), world_bbox=(990, 70, 20, 30))
    assert not s.clear.landing_threat(1, (2, 900, 1100))       # 在落点但技能够不着
    assert s.t == 10. and s.driver.downs == []                 # 只判断，不按键、不等待


def test_duplicate_frames_never_satisfy_landing_confirmation():
    s = Scene()
    s.update_frames = False
    assert not s.clear(1) and 'attack' not in s.driver.downs


def test_targets_disappearing_end_clear_early():
    s = Scene()
    def disappear():
        if 'attack' in s.driver.active:
            s.view['mobs'] = []
    s.on_wait = disappear
    assert s.clear(1)
    assert s.clear.events[-1]['reason'] == 'no_targets'
    assert s.clear.events[-1]['elapsed_s'] < 2.
    assert not s.driver.active


@pytest.mark.parametrize('problem', ['stop', 'focus', 'rope'])
def test_interruption_or_knockback_releases_and_prevents_navigation(problem):
    s = Scene()
    def interrupt():
        if 'attack' not in s.driver.active:
            return
        if problem == 'stop': s.cancelled = True
        elif problem == 'focus': s.foreground = False
        elif problem == 'rope': s.pose.rope_id = 2
    s.on_wait = interrupt
    with pytest.raises(MotionAborted): s.clear(1)
    assert not s.driver.active and s.clear.events[-1]['reason'] == 'interrupted'


def test_stale_perception_after_cast_hands_back_without_failing_the_edge():
    """10-31：P20 放完技能后人物识别短暂不可用，报「清怪后未取得可靠落地定位」被算成跳跃失败，
    导航加惩罚改走 P22→P21→P17 绕回。感知只影响攻击，移动交给动作层自己的定位检查。"""
    s = Scene()
    def degrade():
        if 'attack' in s.driver.active:
            s.view['stale'] = True
    s.on_wait = degrade
    assert s.clear(1)
    assert not s.driver.active


def test_waits_briefly_for_a_fresh_pose_then_hands_back():
    s = Scene()
    def freeze_after_attack():
        if s.clear.caster.holding:
            # 时间戳落在松键之前，不能用作清怪结束后的定位：等满 clear_handback_s 后照常交还
            s.update_frames = False
    s.on_wait = freeze_after_attack
    assert s.clear(1)
    end = s.clear.events[-1]
    cast = next(e for e in s.clear.events if e['kind'] == 'recovery_clear_cast')
    assert end['timestamp']-cast['cast_time'] >= .6+s.cfg['recovery']['clear_handback_s']-.06
    assert not s.driver.active


def test_preflight_scope_is_thread_local_and_restored_even_on_error():
    calls = []
    def check(platform): calls.append(platform); return True
    with pytest.raises(RuntimeError):
        with ground_preflight(check):
            assert before_ground_move(1)
            other = threading.Thread(target=lambda: before_ground_move(2))
            other.start(); other.join()
            raise RuntimeError('test')
    assert calls == [1] and not before_ground_move(3)


def test_intermediate_platforms_and_failed_edge_retries_use_preflight(monkeypatch):
    from src.motion.navigator import Navigator
    from src.topology.model import Edge
    from tests.motion.test_motion import setup
    graph, world, motion, _ = setup(50, 500)
    # 使用真实 Navigator + MotionController.execute，替换动作物理，验证每边/失败重试均检查。
    ids = list(graph.platforms)[:3]
    graph.edges = [Edge(901, ids[0], ids[1], 'jump', 'right', (0, 100), (0, 100), 1.),
                   Edge(902, ids[1], ids[2], 'jump', 'right', (0, 100), (0, 100), 1.)]
    state = NS(platform_id=ids[0], rope_id=None, x=50.)
    monkeypatch.setattr(motion, '_pose', lambda: state)
    attempts = []
    def jump(edge):
        attempts.append(edge.id)
        if len(attempts) > 1:
            state.platform_id = edge.target
        return state.platform_id, ''
    monkeypatch.setattr(motion, '_jump', jump)
    calls = []
    with ground_preflight(lambda source: calls.append(source) or False):
        result = Navigator(motion).navigate(ids[2])
    assert result.ok and calls == [ids[0], ids[0], ids[1]]


def test_each_internal_rope_retry_checks_for_mobs(monkeypatch):
    from tests.motion.test_motion import setup
    graph, world, motion, _ = setup(50, 500)
    source = next(iter(graph.platforms))
    pose = NS(platform_id=source, rope_id=None, x=50.)
    edge = NS(source=source, target=-1, id=901)
    rope = NS(x=100., id=999)
    monkeypatch.setattr(motion, '_pose', lambda: pose)
    monkeypatch.setattr(motion, '_src_bounds', lambda edge: (0., 500.))
    monkeypatch.setattr(motion, 'walk_to_x', lambda *args, **kw: True)
    monkeypatch.setattr(motion, '_wait_still', lambda: 50.)
    monkeypatch.setattr(motion, '_tap', lambda *args: None)
    monkeypatch.setattr(motion, '_on_rope_steady', lambda *args: False)
    monkeypatch.setattr(motion, 'wait_landing', lambda **kw: source)
    calls = []
    with ground_preflight(lambda platform: calls.append(platform) or False):
        landed, reason = motion._climb_up_diagonal(edge, rope, {-1: 50.}, 50.)
    assert landed == source and calls == [source]*int(motion.p.climb_attempts)
    assert not motion.driver.active


def test_recent_clear_is_not_repeated_at_the_same_stop():
    s = Scene()
    assert s.clear(1)
    end = s.t
    assert not s.clear(1) and s.t == end
    # 下一平台不享受前一平台的短去重窗口。
    s.pose.platform_id = s.view['pose']['platform'] = 2
    s.pose.raw_y = 152.
    s.pose.feet_y = s.view['pose']['feet_y'] = 200.
    s.view['mobs'] = [mob(i=99, pid=2)]   # 另一只怪；同一只会被当作刚打死
    assert s.clear(2)


def test_changed_source_after_clear_prevents_takeoff(monkeypatch):
    from tests.motion.test_motion import setup
    graph, world, motion, _ = setup(50, 500)
    edge = graph.edges[0]
    state = NS(platform_id=edge.target, rope_id=None)
    monkeypatch.setattr(motion, '_pose', lambda: state)
    executed = []
    monkeypatch.setattr(motion, '_jump', lambda e: executed.append(e.id))
    with ground_preflight(lambda platform: True):
        result = motion.execute(edge)
    assert not result.ok and '源平台已改变' in result.reason
    assert executed == [] and not motion.driver.active


def test_cooldown_is_respected_when_entering_clear():
    s = Scene('tap')
    s.clear.caster.last_cast_time = s.t
    s.clear(1)
    casts = [e for e in s.clear.events if e['kind'] == 'recovery_clear_cast']
    assert casts and casts[0]['cast_time'] >= 10.+s.clear.caster.interval_s


@pytest.mark.parametrize('owner', ['unstuck', 'sweep'])
def test_combat_worker_installs_clear_only_for_recovery_and_publishes_events(tmp_path, monkeypatch, owner):
    import time
    from src.combat.models import CombatAction
    from tests.combat.test_combat_integration import sweep_loop
    combat, core = sweep_loop(tmp_path)
    calls = []
    cast_time = time.perf_counter()
    class Clear:
        def __init__(self, *args):
            self.caster = NS(last_cast_time=None)
            self.events = []
        def __call__(self, platform):
            calls.append(platform)
            self.caster.last_cast_time = cast_time
            self.events.append(dict(kind='recovery_clear_end', timestamp=cast_time, platform=platform))
            return False
    monkeypatch.setattr('src.combat.recovery_clear.RecoveryClear', Clear)
    def navigate(pid, *_):
        before_ground_move(1)
        before_ground_move(2)
        return NS(ok=True, reason='', steps=[])
    core.navigator.navigate = navigate
    combat.start_session(True, strategy='sweep')
    try:
        combat._submit(CombatAction('navigate', 2, 100., timeout_s=20.), owner, time.perf_counter())
        combat.worker.join(2.)
        assert not combat.worker.is_alive()
        if owner == 'unstuck':
            assert calls == [1, 2] and combat.caster.last_cast_time == cast_time
            before = combat.recovery.status().actions_used
            combat._poll_worker(time.perf_counter())
            assert len([e for e in core.events if e.get('kind') == 'recovery_clear_end']) == 2
            assert combat.recovery.status().actions_used == before
        else:
            assert calls == []
        assert not before_ground_move(3)
    finally:
        combat.stop_session()


@pytest.mark.parametrize('mode', ['hold', 'tap'])
def test_assume_kill_leaves_right_after_the_skill_animation(mode):
    # 10-31：放一次技能后还要等约 1.5s 认出怪死，回位节奏太慢
    s = Scene(mode)
    assert s.clear(1)
    events = s.clear.events
    started = events[0]['timestamp']   # 清怪开始（之前的落地确认不算）
    casts = [e for e in events if e['kind'] == 'recovery_clear_cast']
    assert len(casts) == 1 and events[-1]['reason'] == 'no_targets'
    # 收招（动作 0.6s + 输入延迟）后就走，不再等死亡识别或打满 2s 上限
    assert s.t >= casts[0]['cast_time']+.6
    assert s.t-started < 1.
    assert not s.driver.active and s.driver.downs.count('attack') == 1


def test_presumed_kill_expires_and_a_survivor_is_attacked_again():
    s = Scene()
    assert s.clear(1)
    # 收招刚结束：同一只怪仍在宽限期内，不重复清
    s.clear._last_clear = None
    assert not s.clear(1)
    # 宽限期过后它仍被识别为活怪：重新当作目标
    s.wait(s.cfg['recovery']['clear_kill_grace_s'] + .2)
    assert s.clear(1)
    assert len([e for e in s.clear.events if e['kind'] == 'recovery_clear_cast']) == 2


def test_clear_end_records_nearby_mobs_for_knockback_diagnosis():
    # 10-31：P20 清完怪 0.3s 后被击飞，记录里没有怪物信息无法判断原因
    s = Scene()
    far = mob(i=7, x=100000)
    s.view['mobs'] = s.view['mobs'] + [far]
    assert s.clear(1)
    end = s.clear.events[-1]
    assert end['kind'] == 'recovery_clear_end'
    by_id = {m['id']: m for m in end['mobs']}
    assert 7 not in by_id                      # 太远的不记
    target = by_id[1]
    assert target['presumed'] is True and target['in_box'] is True
    assert set(target) == {'id', 'dx', 'dy', 'action', 'fresh', 'presumed', 'in_box'}
