"""11-08 按手动习惯：移动键和技能键不长时间同时按住，技能后摇做完再移动。"""
import logging
import time

from src.input.input_driver import InputDriver


class Backend:
    def __init__(self, clock):
        self.clock, self.sent = clock, []

    def send(self, physical, down):
        self.sent.append((round(self.clock.t, 4), physical, down))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


KEYS = {"left": "LEFT", "right": "RIGHT", "up": "UP", "jump": "ALT", "attack": "A"}


def driver(**kw):
    clock = Clock()
    backend = Backend(clock)
    d = InputDriver(KEYS, backend, gate=lambda: True, exclusive=True, sleep=clock.sleep, clock=clock, **kw)
    return d, backend, clock


def test_walk_cast_releases_direction_no_sooner_than_overlap():
    d, b, clock = driver(overlap_s=0.04, max_overlap_s=10)
    d.key_down("left")
    clock.t = 1.0
    d.key_down("attack")                  # 走着出手：允许
    clock.t = 1.001
    d.key_up("left")                      # 停步：至少等到技能键按下 40ms 后
    assert b.sent[-1] == (1.04, "LEFT", False) and d.active == {"attack"}
    assert d.overlaps == 0


def test_watchdog_forces_direction_up_when_walk_does_not_stop(caplog):
    d, b, clock = driver(overlap_s=0.04, max_overlap_s=0.05)
    d.key_down("right")
    d.key_down("attack")
    time.sleep(0.2)                       # 看门狗用真实计时器
    assert d.active == {"attack"} and d.overlaps == 1
    assert any("强制松开 right" in r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_movement_down_releases_held_skill_first_and_waits_recovery():
    d, b, clock = driver()
    d.key_down("attack")
    d.key_down("left")                    # 漏掉的路径：先松技能再走，并告警
    assert d.active == {"left"} and d.overlaps == 1
    assert [s[1:] for s in b.sent] == [("A", True), ("A", False), ("LEFT", True)]
    d.key_up("left")
    d.hold_movement_until(5.0)            # 施法后摇到 5.0s
    clock.t = 4.7
    d.key_down("right")
    assert b.sent[-1] == (5.0, "RIGHT", True)


def test_movement_combos_and_non_exclusive_driver_unchanged():
    d, b, clock = driver()
    d.key_down("left")
    d.key_down("jump")                    # 方向+跳跃照常同时按
    assert d.active == {"left", "jump"} and d.overlaps == 0
    plain = InputDriver(KEYS, Backend(clock), gate=lambda: True)
    plain.key_down("attack")
    plain.key_down("left")
    assert plain.active == {"attack", "left"}


def test_overlap_stats_count_combos_and_flag_abnormal(caplog):
    caplog.set_level(logging.INFO)
    d, b, clock = driver(overlap_s=0.04, max_overlap_s=10)
    d.key_down("left"); clock.t = 1.0
    d.key_down("attack"); d.key_up("left")             # 走着出手：重叠 40ms，正常
    d.key_up("attack")
    d.exclusive = False                                # 模拟漏掉的路径
    d.key_down("right"); d.key_down("attack"); clock.t += 0.2
    d.key_up("right")                                  # 技能+方向 200ms：异常
    d.key_down("jump"); d.key_down("left"); clock.t += 0.1
    d.release_all()                                    # attack+jump+left 三键：异常
    stats = d.overlap_stats
    assert stats.total[frozenset({"attack", "left"})][0] == 1
    assert round(stats.total[frozenset({"attack", "left"})][2], 3) == 0.04
    assert stats.abnormal == 2
    d.log_overlaps()
    msgs = [r.getMessage() for r in caplog.records]
    assert any("按键重叠异常：attack+right 同时按住 200ms" in m for m in msgs)
    assert any("本次运行累计" in m and "异常 2 次" in m for m in msgs)


def test_jump_combos_are_not_abnormal():
    d, b, clock = driver()
    d.key_down("right"); d.key_down("jump"); clock.t += 0.5
    d.key_up("jump"); d.key_up("right")
    d.key_down("left"); d.key_down("up"); d.key_down("jump"); clock.t += 0.08   # 跳上绳
    d.release_all()
    assert d.overlap_stats.abnormal == 0 and d.overlap_stats.total[frozenset({"jump", "right"})][0] == 1


def test_direction_release_racing_the_skill_press_still_waits_overlap():
    """11-08 实测：行走线程判断时技能还没按下、取到锁时刚按下，方向键 1ms 内就松了。"""
    import threading
    b = Backend(Clock())
    d = InputDriver(KEYS, b, gate=lambda: True, exclusive=True, overlap_s=0.04, max_overlap_s=10)
    d.key_down("left")
    with d._lock:                                   # 主线程正要按技能
        worker = threading.Thread(target=d.key_up, args=("left",))
        worker.start()                              # 行走线程收尾松方向键，被锁挡住
        time.sleep(0.02)
        d.key_down("attack")
    worker.join(2)
    held = d.overlap_stats.total[frozenset({"attack", "left"})][2]
    assert 0.035 <= held < 0.2 and d.active == {"attack"}


def test_skill_waits_a_short_gap_after_direction_release():
    """11-09 先松再按：松开方向键后至少隔 action_gap_s 才按技能；隔得够久就不等。"""
    d, b, clock = driver()
    d.action_gap_s = 0.03
    d.key_down("left"); clock.t = 1.0
    d.key_up("left")
    d.key_down("attack")
    assert b.sent[-1] == (1.03, "A", True)
    d.key_up("attack"); clock.t = 5.0
    d.key_down("right"); d.key_up("right"); clock.t = 5.5
    d.key_down("attack")
    assert b.sent[-1] == (5.5, "A", True)


class Repeats:
    """假 Raw Input：方向键从 t0 起每 period 自动重复一次。"""
    def __init__(self, clock, t0, period=0.031):
        self.clock, self.t0, self.period = clock, t0, period

    def last_repeat(self, name):
        now = self.clock()
        if now < self.t0:
            return None
        return self.t0 + int((now-self.t0)/self.period)*self.period


def guarded_driver(t0, period=0.031):
    d, b, clock = driver()
    d.repeat_monitor = Repeats(clock, t0, period)
    d.repeat_guard_s, d.repeat_safe_s = 0.007, 0.026
    return d, b, clock


def test_release_right_after_a_repeat_waits_out_the_guard():
    """11-09 三次卡键：松键落在自动重复后 0.2~4.4ms。刚重复过就等满 7ms 再松。"""
    d, b, clock = guarded_driver(t0=1.0)
    d.key_down("left")
    clock.t = 1.0+3*0.031+0.001                      # 第 3 次重复后 1ms
    d.key_up("left")
    t_up = b.sent[-1][0]
    assert b.sent[-1][1:] == ("LEFT", False)
    assert 0.007 <= t_up-(1.0+3*0.031) <= 0.009 and d.guarded == 1


def test_release_late_in_the_gap_waits_for_next_repeat():
    d, b, clock = guarded_driver(t0=1.0)
    d.key_down("left")
    clock.t = 1.0+0.029                               # 离上次重复 29ms，下一次随时会来
    d.key_up("left")
    t_up = b.sent[-1][0]
    assert 1.031+0.007 <= t_up <= 1.031+0.009          # 等下一次重复过去 7ms


def test_release_in_the_safe_middle_or_without_repeat_is_immediate():
    d, b, clock = guarded_driver(t0=1.0)
    d.key_down("left")
    clock.t = 1.0+0.015
    d.key_up("left")
    assert b.sent[-1] == (1.015, "LEFT", False) and d.guarded == 0
    d.key_down("right"); clock.t = 0.5                 # 还没开始重复（按住不到半秒）
    d2, b2, c2 = guarded_driver(t0=9.0)
    d2.key_down("right"); c2.t = 1.0
    d2.key_up("right")
    assert b2.sent[-1] == (1.0, "RIGHT", False)


def test_raw_monitor_tracks_last_repeat_of_esp32_keys_only():
    from src.input.key_audit import RawKeyboardMonitor
    raw = RawKeyboardMonitor()
    raw._names = {11: r"\?\HID#VID_303A&PID_1001#x", 22: r"\?\HID#VID_046D&PID_C31C#y"}
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0, t=1.0)
    assert raw.last_repeat("LEFT") is None
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0, t=1.5)          # 自动重复
    raw.on_key(22, 0x4D, RawKeyboardMonitor.RI_KEY_E0, t=1.5)
    raw.on_key(22, 0x4D, RawKeyboardMonitor.RI_KEY_E0, t=1.6)          # 别的键盘的重复不算
    assert raw.last_repeat("left") == 1.5 and raw.last_repeat("RIGHT") is None
    raw.on_key(11, 0x4B, RawKeyboardMonitor.RI_KEY_E0 | RawKeyboardMonitor.RI_KEY_BREAK, t=1.6)
    assert raw.last_repeat("LEFT") is None


def test_zero_length_direction_tap_is_held_to_minimum():
    """11-12：后摇期间挂起的走路按键在动作取消后按下又立即松开（0ms），游戏漏了松开。"""
    d, b, clock = driver()
    clock.t = 5.0
    d.key_down("left")
    d.key_up("left")
    d.key_down("right")
    downs = [(t, k, v) for t, k, v in b.sent if k in ("LEFT", "RIGHT")]
    assert downs[0] == (5.0, "LEFT", True)
    assert downs[1][1:] == ("LEFT", False) and downs[1][0] >= 5.0 + d.min_direction_hold_s - 1e-9
    assert downs[2][1:] == ("RIGHT", True) and downs[2][0] >= downs[1][0]
    assert d.short_holds == 1


def test_normal_direction_hold_is_not_delayed():
    d, b, clock = driver()
    d.key_down("right")
    clock.t += 0.2
    d.key_up("right")
    assert b.sent[-1] == (0.2, "RIGHT", False) and d.short_holds == 0


def test_min_hold_disabled_and_not_applied_to_other_keys():
    d, b, clock = driver()
    d.key_down("jump")
    d.key_up("jump")
    assert b.sent[-1] == (0.0, "ALT", False)
    d.min_direction_hold_s = 0
    d.key_down("left")
    d.key_up("left")
    assert b.sent[-1] == (0.0, "LEFT", False) and d.short_holds == 0
