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


def test_shutdown_stats_line(caplog):
    caplog.set_level(logging.INFO)
    d, b, clock = driver()
    clock.t = 5.0
    d.key_down("left"); d.key_up("left")                # 0ms 点按：补足
    d.log_stats()
    assert any("按键统计" in r.getMessage() and "方向键过短点按补足 1 次" in r.getMessage() for r in caplog.records)


def test_direction_release_racing_the_skill_press_still_waits_overlap():
    """11-08 实测：行走线程判断时技能还没按下、取到锁时刚按下，方向键 1ms 内就松了。"""
    import threading

    class Timed:
        def __init__(self):
            self.sent = []

        def send(self, physical, down):
            self.sent.append((time.perf_counter(), physical, down))
    b = Timed()
    d = InputDriver(KEYS, b, gate=lambda: True, exclusive=True, overlap_s=0.04, max_overlap_s=10)
    d.key_down("left")
    with d._lock:                                   # 主线程正要按技能
        worker = threading.Thread(target=d.key_up, args=("left",))
        worker.start()                              # 行走线程收尾松方向键，被锁挡住
        time.sleep(0.02)
        d.key_down("attack")
    worker.join(2)
    at = {(k, v): t for t, k, v in b.sent}
    held = at[("LEFT", False)] - at[("A", True)]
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


def test_action_gap_uses_lognormal_hold_sampler_when_humanize_enabled():
    import random
    from src.input.humanize import HoldSampler

    d, b, clock = driver()
    d.action_gap_s = 0.03
    d.holds = HoldSampler({"action_gap": [25, 38, 75]}, rng=random.Random(42))
    gaps = []
    for i in range(30):
        t = float(i) * 2.0 + 1.0
        clock.t = t
        d.key_down("left")
        clock.t = t + 0.1
        d.key_up("left")
        d.key_down("attack")
        gaps.append(round((b.sent[-1][0] - (t + 0.1)) * 1000, 2))
        d.key_up("attack")
    assert min(gaps) >= 25.0 and max(gaps) <= 75.0
    assert len(set(gaps)) > 15


def test_key_down_aborts_without_pressing_when_cancelled_during_recovery_wait():
    import threading

    d, b, clock = driver()
    cancel = threading.Event()
    d.hold_movement_until(10.5)
    clock.t = 10.0

    def fake_sleep(dt):
        clock.t += dt
        cancel.set()

    d._sleep = fake_sleep
    # 使用不带 wait 的简易取消对象以走 _sleep 分支
    class Flag:
        def is_set(self):
            return cancel.is_set()
    d.key_down("right", cancel=Flag())
    assert "right" not in d.active and b.sent == []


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
