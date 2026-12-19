"""平台内走位用水平瞬移（11-14 用户规则）：距离够才用、离跌落边 150+击飞距离内不用、间隔 ≥700ms。"""

import threading
from dataclasses import replace

from src.combat.sweep.motion import flow_walk
from src.input.input_driver import InputDriver
from src.motion.controller import MotionController
from src.topology.builder import build_graph
from tests.motion.test_motion import KEYS, MP, World
from tests.topology.test_topology import DOC, PARAMS, PHYS

TP_KEYS = {**KEYS, "teleport": "SPACE"}
TP = replace(MP, teleport=1, teleport_px=150, teleport_fall_margin_px=100, teleport_gap_ms=700,
             teleport_lead_ms=10, teleport_tap_ms=60, teleport_confirm_s=.35)


class TeleportWorld(World):
    """在地面上按着方向键按下瞬移键：水平瞬移 150px（走出平台就掉下去）。"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.teleports = []

    def send(self, physical, down):
        name = {v: k for k, v in TP_KEYS.items()}[physical]
        self.pending.append((self.t + self.input_latency, name, down))
        self._apply_inputs(self.t)

    def step(self, dt):
        pressed = self.keys - self.prev_keys
        d = ("right" in self.keys) - ("left" in self.keys)
        if "teleport" in pressed and self.platform is not None and self.rope is None and d:
            self.teleports.append((self.t, self.x))
            self.x += d * 150
            sy = self.platform.surface_y_at(self.x)
            if sy is None:
                self.platform, self.vy = None, 0.0
        super().step(dt)


def setup(x, params=TP, keys=TP_KEYS, exclusive=False):
    g = build_graph(DOC, PHYS, PARAMS)          # P3：x 0..1000，左端跌落边、右端向上的墙
    w = TeleportWorld(g, x, 500, params.input_latency_ms / 1000)
    drv = InputDriver(keys, w, gate=lambda: True, exclusive=exclusive, sleep=w.sleep, clock=lambda: w.t)
    mc = MotionController(drv, w.pose, g, PHYS.walk_speed, params, threading.Event(),
                          clock=lambda: w.t, sleep=w.sleep, physics=PHYS)
    return w, mc


def test_long_walk_uses_teleport_and_still_converges():
    w, mc = setup(100)
    assert mc.walk_to_x(700)
    assert abs(w.x - 700) <= 16 and w.platform is not None
    assert w.teleports and mc.teleport_stats['jumped'] == len(w.teleports)
    plain_w, plain = setup(100, replace(TP, teleport=0))
    assert plain.walk_to_x(700)
    assert not plain_w.teleports and w.t < plain_w.t


def test_short_distance_walks():
    w, mc = setup(300)
    assert mc.walk_to_x(450)                  # 150 < 150 + 到达容差
    assert not w.teleports


def test_no_teleport_within_150_plus_knockback_of_a_fall_edge():
    # P3 左端 x=0 是跌落边：往左离边 x，x=240 时 < 250 只能走
    w, mc = setup(240)
    assert mc.walk_to_x(40)
    assert not w.teleports
    w, mc = setup(600)
    assert mc.walk_to_x(40)
    assert w.teleports and all(x >= 250 for _t, x in w.teleports)
    assert w.platform is not None


def test_wall_end_only_keeps_the_walk_margin():
    # P3 右端 x=1000 是向上的墙，掉不下去：离墙 240 也照样瞬移（150 + 走位边距 20）
    w, mc = setup(760)
    assert mc.walk_to_x(960)
    assert w.teleports and w.platform is not None


def test_teleports_are_spaced_by_the_gap():
    w2, mc2 = setup(30)
    assert mc2.walk_to_x(980, bounds=(0, 1000))
    times = [t for t, _x in w2.teleports]
    assert len(times) >= 2
    assert all(b - a >= .7 - 1e-6 for a, b in zip(times, times[1:]))


def test_random_teleport_gap_is_respected_and_varies():
    """11-25：input.humanize.teleport_gap（毫秒）每按一次瞬移就随机取下一次的间隔。"""
    import random
    from src.input.humanize import HoldSampler
    gaps = []
    for seed in range(6):
        w, mc = setup(30)
        mc.driver.holds = HoldSampler({"teleport_gap": [800, 900, 1100]}, rng=random.Random(seed))
        assert mc.walk_to_x(980, bounds=(0, 1000))
        times = [t for t, _x in w.teleports]
        gaps += [b - a for a, b in zip(times, times[1:])]
    assert gaps and min(gaps) >= .8 - 1e-6
    assert len({round(g, 2) for g in gaps}) > 1


def test_no_teleport_key_or_disabled_means_walking():
    w, mc = setup(100, keys=KEYS)
    assert mc.walk_to_x(700) and not w.teleports
    w, mc = setup(100, params=replace(TP, teleport=0))
    assert mc.walk_to_x(700) and not w.teleports


def test_flow_walk_teleports_then_keeps_walking():
    w, mc = setup(100)
    assert flow_walk(mc, 700, bounds=(0, 1000), settle=True)
    assert w.teleports and w.platform is not None
    assert abs(w.x - 700) <= 60


def test_chase_teleport_counts_elapsed_time_and_direction_lead():
    for elapsed in (0., .04, .12):
        w, mc = setup(100, exclusive=True)
        released = w.t
        w.sleep(elapsed)
        mc.driver.hold_movement_until(released + .5)
        assert flow_walk(mc, 265, teleport_not_before=released + .080)
        expected = released + max(.080, elapsed + TP.teleport_lead_ms / 1000)
        assert abs(mc._last_teleport - expected) < .001


def test_cancel_chase_while_waiting_for_teleport():
    import pytest
    from src.motion.base import MotionAborted

    w, mc = setup(100, exclusive=True)
    def cancel_wait(dt):
        assert dt > .02
        raise MotionAborted('追击取消')

    mc.sleep = cancel_wait
    with pytest.raises(MotionAborted):
        flow_walk(mc, 265, teleport_not_before=w.t + .080)
    assert not mc.teleport_stats['used'] and not mc.driver.active


def test_teleport_cancels_cast_recovery_instead_of_waiting():
    # 11-14 用户：瞬移会取消技能后摇；刚放完技能（后摇 0.5s）要走远路时直接瞬移，不等后摇
    w, mc = setup(100, exclusive=True)
    mc.driver.hold_movement_until(w.t + .5)
    assert flow_walk(mc, 700, bounds=(0, 1000))
    assert w.teleports and w.teleports[0][0] < .2
    assert mc.teleport_stats.get('cancelled_recovery') == 1
    assert mc.driver.movement_hold_remaining() == 0


def test_short_walk_still_waits_for_cast_recovery():
    w, mc = setup(300, exclusive=True)
    mc.driver.hold_movement_until(w.t + .5)
    assert flow_walk(mc, 400, bounds=(0, 1000))
    assert not w.teleports
    assert w.t >= .5 and not mc.teleport_stats.get('cancelled_recovery')


def test_no_direction_tap_when_teleport_lands_within_coast():
    # 11-14 实测：瞬移落点离目标已在滑行距离内，还按下方向键又马上松开（0~20ms 点按，ESP32 卡键诱因）
    w, mc = setup(100, exclusive=True)
    assert flow_walk(mc, 265, bounds=(0, 1000), settle=True)
    assert len(w.teleports) == 1
    assert mc.driver.short_holds == 0
    assert abs(w.x - 265) <= 40


def test_engage_cancel_right_after_teleport_never_presses_direction():
    # 11-14 复测：瞬移落到怪旁边，战斗在下一帧叫停出手；跳变后先等一帧，叫停时不再按方向键
    w, mc = setup(100, exclusive=True)
    original = mc.teleport_toward

    def teleport_then_cancel(pose, target, **kwargs):
        w_cancel_at = w.t + .12                 # 跳变后等待期内（模拟世界里跳变几乎即时）战斗叫停
        orig_tick = mc._tick

        def tick():
            if w.t >= w_cancel_at:
                mc.cancel.set()
            orig_tick()
        mc._tick = tick
        try:
            return original(pose, target, **kwargs)
        finally:
            mc._tick = orig_tick
    mc.teleport_toward = teleport_then_cancel
    try:
        flow_walk(mc, 700, bounds=(0, 1000))
    except Exception:
        pass
    assert len(w.teleports) == 1
    assert mc.driver.short_holds == 0
    assert not ({'left', 'right'} & mc.driver.active)


def test_direction_key_outlives_the_teleport_press_by_release_after():
    # 11-15 ESP32：方向键和瞬移键同一毫秒松开，游戏吞了方向键松开 → 左键卡住跌落
    w, mc = setup(100)
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))
    assert mc.walk_to_x(700)
    tp_down = next(t for t, k, d in log if k == 'SPACE' and d)
    right_up = next(t for t, k, d in log if k == 'RIGHT' and not d and t > tp_down)
    assert right_up - tp_down >= TP.teleport_release_after_s - 1e-6


def test_direction_key_held_and_released_even_when_cancelled_mid_teleport():
    # 被叫停打断（追到怪停步出手）时：战斗注入的 sleep 会抛出，方向键也要按满再松，且一定松开
    from src.motion.base import MotionAborted
    w, mc = setup(100)
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))

    def combat_sleep(dt):                 # 与 actions._motion_wait 一样：叫停就抛出
        if mc.cancel.is_set():
            raise MotionAborted('急停')
        w.sleep(dt)
    mc.sleep = combat_sleep
    orig_tap = mc._tap

    def tap_then_cancel(key, hold_s):
        orig_tap(key, hold_s)
        if key == 'teleport':
            mc.cancel.set()               # 瞬移键刚松，战斗就叫停
    mc._tap = tap_then_cancel
    try:
        mc.teleport_toward(w.pose(), 700)
    except MotionAborted:
        pass
    tp_down = next(t for t, k, d in log if k == 'SPACE' and d)
    right_up = [t for t, k, d in log if k == 'RIGHT' and not d]
    assert right_up and right_up[0] - tp_down >= TP.teleport_release_after_s - 1e-6
    assert 'right' not in mc.driver.active


def test_stall_resyncs_the_opposite_key():
    # 按住右键却不动（游戏卡着左键，左右抵消）：补按一次左键再中止
    from src.motion.base import MotionAborted
    w, mc = setup(400, params=replace(TP, teleport=0, stall_s=1.2, stall_px=6))
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))
    w.keys.add('left')                    # 游戏里左键被卡住
    w.prev_keys.add('left')
    try:
        mc.walk_to_x(700, timeout=5)
    except MotionAborted:
        pass
    assert any(k == 'LEFT' and d for _t, k, d in log)
    assert any(k == 'LEFT' and not d for _t, k, d in log)
    assert mc.teleport_stats.get('phantom_resync') == 1


def test_failed_teleport_drifting_backwards_resyncs_the_stuck_key():
    # 11-15 实录：游戏卡着左键，朝右瞬移连续不跳，人物反而一路往左走下 P18
    w, mc = setup(600)
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))
    w.keys.add('left')
    w.prev_keys.add('left')
    mc.walk_to_x(900, timeout=6)
    assert mc.teleport_stats.get('phantom_resync', 0) >= 1
    assert any(k == 'LEFT' and not d for _t, k, d in log)
    assert 'left' not in w.keys                  # 补按后游戏里的左键松开了
    assert w.platform is not None and abs(w.x - 900) <= 16


def test_driver_teleport_ready_at_applies_to_all_entries_and_sets_cast_ready_at():
    """12-04：施法完→瞬移间隔经 driver.teleport_ready_at 统一约束所有入口，同时瞬移按下写入 driver.cast_ready_at。"""
    import random
    from src.input.humanize import HoldSampler
    w, mc = setup(100)
    mc.driver.holds = HoldSampler({
        'teleport_lead': [15, 25, 45],
        'teleport': [50, 62, 95],
        'teleport_release_after': [120, 145, 190],
        'teleport_settle': [80, 110, 160],
        'teleport_to_cast': [170, 210, 280],
    }, rng=random.Random(19))
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))
    mc.driver.last_cast_release_at = w.t
    mc.driver.teleport_ready_at = w.t + 0.340    # 模拟 CastController._hold_movement 写入
    assert mc.teleport_toward(w.pose(), 500)     # 不传 not_before（如 _walk_to_x / _teleport_step）也必须遵守
    tp_down = next(t for t, k, d in log if k == 'SPACE' and d)
    assert tp_down >= 0.340 - 1e-3
    assert abs(mc.driver.last_teleport_at - tp_down) <= 1e-3
    assert tp_down + 0.170 <= mc.driver.cast_ready_at <= tp_down + 0.280 + 1e-6


def test_interrupted_teleport_rechecks_jumped_in_finally():
    """12-04：瞬移按下后立刻被战斗叫停，等完 release_after 后补看一次定位，应正确记 jumped=1。"""
    from src.motion.base import MotionAborted
    w, mc = setup(100)
    orig_tap = mc._tap
    def tap_then_cancel(key, hold_s):
        orig_tap(key, hold_s)
        if key == 'teleport':
            mc.cancel.set()
    mc._tap = tap_then_cancel
    try:
        mc.teleport_toward(w.pose(), 700)
    except MotionAborted:
        pass
    assert mc.teleport_stats['jumped'] == 1


def test_teleport_walk_tail_px_works_for_walk_to_x_and_flow_walk():
    tail_tp = replace(TP, teleport_walk_tail_px=(35.0, 65.0, 115.0))
    # Remaining distance 175 < 150 + 35 (min tail) -> walks cleanly without AttributeError or teleporting
    w, mc = setup(300, params=tail_tp)
    assert mc.walk_to_x(475)
    assert not w.teleports

    w2, mc2 = setup(300, params=tail_tp)
    assert flow_walk(mc2, 475, bounds=(0, 1000))
    assert not w2.teleports

    # Long distance still teleports
    w3, mc3 = setup(100, params=tail_tp)
    assert flow_walk(mc3, 700, bounds=(0, 1000))
    assert w3.teleports


def test_resync_key_uses_resync_tap_sampler():
    import random
    from src.input.humanize import HoldSampler
    w, mc = setup(300)
    mc.driver.holds = HoldSampler({"resync_tap": [40, 56, 95]}, rng=random.Random(9))
    log = []
    orig = w.send
    w.send = lambda physical, down: (log.append((w.t, physical, down)), orig(physical, down))
    durs = []
    for _ in range(15):
        log.clear()
        assert mc._resync_key("left", "test")
        durs.append(round((log[1][0] - log[0][0]) * 1000, 1))
    assert min(durs) >= 40.0 - 1e-3 and max(durs) <= 95.0 + 1e-3
    assert len(set(durs)) > 5


def test_reverse_teleport_uses_longer_right_skewed_lead_and_release_after(caplog):
    """12-18 方案 A：面向与瞬移方向相反时使用更长且偏右分布的反向提前量与松键延迟；同向保持原配置。"""
    import json
    import logging
    import random
    from src.input.humanize import HoldSampler

    caplog.set_level(logging.INFO, logger='src.motion.controller')
    holds_cfg = {
        'teleport': [50, 62, 95],
        'teleport_lead': [15, 25, 45],
        'teleport_reverse_lead': [55, 75, 130],
        'teleport_release_after': [120, 145, 190],
        'teleport_reverse_release_after': [180, 215, 265],
        'teleport_settle': [80, 110, 160],
        'teleport_gap': [800, 900, 1100],
    }

    same_leads, same_rels = [], []
    rev_leads, rev_rels = [], []
    for seed in range(20):
        # 同向：默认朝右，向右瞬移
        w, mc = setup(100)
        mc.driver.holds = HoldSampler(holds_cfg, rng=random.Random(seed))
        log_ev = []
        orig = w.send
        w.send = lambda physical, down, L=log_ev, O=orig, W=w: (L.append((W.t, physical, down)), O(physical, down))
        mc.driver.facing = 'right'
        assert mc.teleport_toward(w.pose(), 500)
        dir_down = next(t for t, k, d in log_ev if k == 'RIGHT' and d)
        tp_down = next(t for t, k, d in log_ev if k == 'SPACE' and d)
        dir_up = next(t for t, k, d in log_ev if k == 'RIGHT' and not d and t > tp_down)
        same_leads.append((tp_down - dir_down) * 1000)
        same_rels.append((dir_up - tp_down) * 1000)

        # 反向：朝左，向右瞬移
        w2, mc2 = setup(100)
        mc2.driver.holds = HoldSampler(holds_cfg, rng=random.Random(seed))
        log_ev2 = []
        orig2 = w2.send
        w2.send = lambda physical, down, L=log_ev2, O=orig2, W=w2: (L.append((W.t, physical, down)), O(physical, down))
        mc2.driver.facing = 'left'
        assert mc2.teleport_toward(w2.pose(), 500)
        dir_down2 = next(t for t, k, d in log_ev2 if k == 'RIGHT' and d)
        tp_down2 = next(t for t, k, d in log_ev2 if k == 'SPACE' and d)
        dir_up2 = next(t for t, k, d in log_ev2 if k == 'RIGHT' and not d and t > tp_down2)
        rev_leads.append((tp_down2 - dir_down2) * 1000)
        rev_rels.append((dir_up2 - tp_down2) * 1000)

    assert min(same_leads) >= 15.0 - 0.5 and max(same_leads) <= 45.0 + 0.5
    assert min(same_rels) >= 120.0 - 0.5 and max(same_rels) <= 190.0 + 20.0
    assert min(rev_leads) >= 55.0 - 0.5 and max(rev_leads) <= 130.0 + 0.5
    assert min(rev_rels) >= 180.0 - 0.5 and max(rev_rels) <= 265.0 + 20.0
    assert sorted(rev_leads)[len(rev_leads) // 2] > sorted(same_leads)[len(same_leads) // 2] + 30.0

    # 校验结构化日志携带 reverse / prev_facing / release_after_ms
    recs = [json.loads(r.getMessage().split('瞬移记录 ', 1)[1])
            for r in caplog.records if '瞬移记录 ' in r.getMessage()]
    assert any(r['reverse'] is False and r['prev_facing'] == 'right' and 'release_after_ms' in r for r in recs)
    assert any(r['reverse'] is True and r['prev_facing'] == 'left' and r['lead_ms'] >= 55.0 for r in recs)


def test_visual_facing_mismatch_triggers_reverse_teleport_timing():
    """按键朝向以为是 right，但画面朝向在宽限期后仍确认是 left：向右瞬移仍应走反向分档。"""
    import random
    from src.input.humanize import HoldSampler

    w, mc = setup(100)
    mc.driver.holds = HoldSampler({
        'teleport': [50, 62, 95],
        'teleport_lead': [15, 25, 45],
        'teleport_reverse_lead': [55, 75, 130],
        'teleport_release_after': [120, 145, 190],
        'teleport_reverse_release_after': [180, 215, 265],
    }, rng=random.Random(7))
    mc.driver.facing = 'right'
    mc.driver.facing_changed_at = 0.0
    mc.driver.visual_facing = 'left'
    mc.driver.visual_facing_at = 1.0
    log_ev = []
    orig = w.send
    w.send = lambda physical, down: (log_ev.append((w.t, physical, down)), orig(physical, down))
    assert mc.teleport_toward(w.pose(), 500)
    dir_down = next(t for t, k, d in log_ev if k == 'RIGHT' and d)
    tp_down = next(t for t, k, d in log_ev if k == 'SPACE' and d)
    dir_up = next(t for t, k, d in log_ev if k == 'RIGHT' and not d and t > tp_down)
    assert 55.0 - 0.5 <= (tp_down - dir_down) * 1000 <= 130.0 + 0.5
    assert (dir_up - tp_down) * 1000 >= 180.0 - 0.5


def test_reverse_teleport_respects_cast_to_reverse_teleport_while_same_uses_regular():
    """12-18：松技能后反向瞬移遵守更长的 reverse_teleport_ready_at（避开 340~400ms 锁朝向窗口），同向仍用 teleport_ready_at。"""
    import random
    from src.input.humanize import HoldSampler

    holds_cfg = {
        'teleport': [50, 62, 95],
        'teleport_lead': [15, 25, 45],
        'teleport_reverse_lead': [55, 75, 130],
        'teleport_release_after': [120, 145, 190],
        'teleport_reverse_release_after': [180, 215, 265],
    }

    # 同向：只受 teleport_ready_at (0.34s) 约束
    w1, mc1 = setup(100)
    mc1.driver.holds = HoldSampler(holds_cfg, rng=random.Random(3))
    mc1.driver.facing = 'right'
    mc1.driver.teleport_ready_at = 0.340
    mc1.driver.reverse_teleport_ready_at = 0.520
    log1 = []
    orig1 = w1.send
    w1.send = lambda physical, down: (log1.append((w1.t, physical, down)), orig1(physical, down))
    assert mc1.teleport_toward(w1.pose(), 500)
    tp1 = next(t for t, k, d in log1 if k == 'SPACE' and d)
    assert 0.335 <= tp1 < 0.420

    # 反向：受 reverse_teleport_ready_at (0.52s) 约束
    w2, mc2 = setup(100)
    mc2.driver.holds = HoldSampler(holds_cfg, rng=random.Random(3))
    mc2.driver.facing = 'left'
    mc2.driver.teleport_ready_at = 0.340
    mc2.driver.reverse_teleport_ready_at = 0.520
    log2 = []
    orig2 = w2.send
    w2.send = lambda physical, down: (log2.append((w2.t, physical, down)), orig2(physical, down))
    assert mc2.teleport_toward(w2.pose(), 500)
    tp2 = next(t for t, k, d in log2 if k == 'SPACE' and d)
    assert tp2 >= 0.520 - 1e-3
