import random
import statistics

import pytest
import yaml

from src.input.humanize import HoldSampler, hold_s
from src.common.config import ROOT


def test_samples_stay_inside_range_with_right_skew():
    s = HoldSampler({"jump": [60, 85, 150]}, sigma=0.5, rng=random.Random(1))
    v = [s.seconds("jump", 0.08) * 1000 for _ in range(20000)]
    assert min(v) >= 60 and max(v) <= 150
    assert abs(statistics.median(v) - 85) < 1.5
    assert statistics.mean(v) > statistics.median(v)          # 偏右：长尾在上方
    assert sum(x > 140 for x in v) < 0.02 * len(v)            # 重抽：上限处不堆尖峰
    assert len({round(x) for x in v}) > 40                    # 不是几个固定值


def test_unlisted_name_and_missing_sampler_keep_fixed_value():
    s = HoldSampler({"jump": [60, 85, 150]})
    assert s.seconds("teleport", 0.06) == 0.06

    class Bare:
        pass
    assert hold_s(Bare(), "jump", 0.08) == 0.08
    d = Bare()
    d.holds = s
    assert 0.06 <= hold_s(d, "jump", 0.08) <= 0.15


def test_disabled_or_absent_config_gives_none():
    assert HoldSampler.from_cfg(None) is None
    assert HoldSampler.from_cfg({"enabled": False, "holds_ms": {"jump": [60, 85, 150]}}) is None


@pytest.mark.parametrize("bad", [[90, 85, 150], [60, 160, 150], [-1, 5, 10]])
def test_rejects_bad_ranges(bad):
    with pytest.raises(ValueError):
        HoldSampler({"jump": bad})


def test_default_config_ranges_respect_game_limits():
    cfg = yaml.safe_load((ROOT / "config/default.yaml").read_text(encoding="utf-8"))
    hz = cfg["input"]["humanize"]
    s = HoldSampler.from_cfg(hz)
    assert s is not None
    r = s.ranges
    # 瞬移键必须比方向键先松开足够久（11-15：两键同一刻松开，方向键松开被游戏吞掉）
    assert r["teleport"][2] <= cfg["motion"]["teleport_release_after_s"] * 1000 - 20
    assert r["teleport"][2] <= r["teleport_release_after"][0] - 20
    assert r["teleport_lead"][2] < cfg["motion"]["pulse_on_ms"]  # 低于 90ms 起步阈值，同时打破 8~20ms 超人窄分布
    assert r["facing"][0] >= cfg["input"]["min_direction_hold_ms"]
    assert r["facing"][2] < cfg["motion"]["pulse_on_ms"]      # 转身点按不能产生位移
    assert r["teleport_gap"][0] >= 610 + 100                  # 11-14 实测 560ms 被吞、≥610 全成功，再留余量
    assert r["min_direction"][0] >= cfg["input"]["min_direction_hold_ms"]
    assert r["min_direction"][2] < cfg["motion"]["pulse_on_ms"]
    # H10 / H9：剩余动作时长与多键错峰松开均已接入随机化且符合安全范围
    assert 15 <= r["pre_run"][0] < r["pre_run"][2] <= 70
    assert 35 <= r["down_jump_lead"][0] < r["down_jump_lead"][2] <= 120
    assert 150 <= r["down_jump_hold"][0] < r["down_jump_hold"][2] <= 400
    assert 70 <= r["pulse_on"][0] < r["pulse_on"][2] <= 150
    assert 250 <= r["recovery_step_back"][0] < r["recovery_step_back"][2] <= 600
    assert 50 <= r["recovery_hop"][0] < r["recovery_hop"][2] <= 160
    assert 5 <= r["release_stagger"][0] < r["release_stagger"][2] <= 50


def test_short_direction_tap_is_padded_to_a_random_length():
    from src.input.input_driver import InputDriver
    clock = {"t": 0.0}
    sent = []

    class Backend:
        def send(self, physical, down):
            sent.append((physical, down, clock["t"]))
    d = InputDriver({"left": "LEFT"}, Backend(), gate=lambda: True,
                    sleep=lambda s: clock.__setitem__("t", clock["t"] + max(0.0, s)), clock=lambda: clock["t"])
    d.holds = HoldSampler({"min_direction": [30, 40, 70]}, rng=random.Random(5))
    holds = []
    for _ in range(200):
        d.key_down("left")
        d.key_up("left")
        holds.append(round((sent[-1][2] - sent[-2][2]) * 1000, 1))
    assert min(holds) >= 30 and max(holds) <= 70
    assert len(set(holds)) > 50 and abs(statistics.median(holds) - 40) < 2


def test_teleport_gap_config_is_in_milliseconds():
    """配置写毫秒 [800, 900, 1100]，取出来是秒 0.8~1.1。"""
    class Drv:
        holds = HoldSampler({"teleport_gap": [800, 900, 1100]}, rng=random.Random(2))
    gaps = [hold_s(Drv(), "teleport_gap", 0.9) for _ in range(2000)]
    assert min(gaps) >= 0.8 and max(gaps) <= 1.1
    assert abs(statistics.median(gaps) - 0.9) < 0.01


def test_release_soft_staggers_multi_key_and_skips_empty():
    """H9：常规场景零键不发空包、单键发单键 KEYUP、多键按 release_stagger 错峰逐键松开。"""
    from src.input.input_driver import InputDriver

    clock = {"t": 1.0}
    sent = []
    bulk = []

    class Backend:
        def send(self, physical, down):
            sent.append((physical, down, round(clock["t"], 6)))

        def release_all(self):
            bulk.append(clock["t"])

    d = InputDriver({"left": "LEFT", "jump": "ALT", "down": "DOWN"}, Backend(), gate=lambda: True,
                    sleep=lambda s: clock.__setitem__("t", clock["t"] + max(0.0, s)),
                    clock=lambda: clock["t"])
    d.holds = HoldSampler({"release_stagger": [6, 14, 32]}, rng=random.Random(7))

    # 0 键按着：不发多余空包
    d.release_soft()
    assert sent == [] and bulk == []

    # 1 键按着：发单键 KEYUP，不走 bulk CMD_ALL_UP
    d.key_down("left")
    sent.clear()
    d.release_soft()
    assert len(sent) == 1 and sent[0][:2] == ("LEFT", False) and bulk == [] and not d.active

    # 3 键同时按着：逐键错峰释放，间隔落在 [6, 32]ms，不走 bulk
    d.key_down("left")
    d.key_down("jump")
    d.key_down("down")
    sent.clear()
    d.release_soft()
    assert len(sent) == 3 and all(not down for _, down, _ in sent) and bulk == [] and not d.active
    gaps_ms = [(sent[i + 1][2] - sent[i][2]) * 1000 for i in range(2)]
    assert all(6.0 <= g <= 32.0 for g in gaps_ms)

    # 急停 release_all() 仍走立即 bulk CMD_ALL_UP
    d.key_down("left")
    d.key_down("jump")
    sent.clear()
    d.release_all()
    assert len(bulk) == 1 and sent == [] and not d.active


def test_hold_sampler_ms_returns_raw_units():
    s = HoldSampler({"tail": [35, 65, 115]}, sigma=0.5, rng=random.Random(3))
    vals = [s.ms("tail", 65.0) for _ in range(1000)]
    assert min(vals) >= 35.0 and max(vals) <= 115.0
    assert abs(statistics.median(vals) - 65.0) < 2.5
    assert s.ms("missing", 42.0) == 42.0


def test_release_soft_enforces_min_hold_for_direction_keys():
    from src.input.input_driver import InputDriver

    clock = {"t": 1.0}
    sent = []

    class Backend:
        def send(self, physical, down):
            sent.append((physical, down, round(clock["t"], 6)))

    d = InputDriver({"left": "LEFT", "up": "UP", "down": "DOWN"}, Backend(), gate=lambda: True,
                    sleep=lambda s: clock.__setitem__("t", clock["t"] + max(0.0, s)),
                    clock=lambda: clock["t"])
    d.holds = HoldSampler({"min_direction": [30, 40, 70], "release_stagger": [6, 14, 32]}, rng=random.Random(11))
    for k in ("left", "up", "down"):
        d.key_down(k)
        d.release_soft()
        down_t = sent[-2][2]
        up_t = sent[-1][2]
        assert 0.030 - 1e-6 <= up_t - down_t <= 0.070 + 1e-6


def test_direction_reverse_gap_enforces_right_skewed_delay_and_cancels_cleanly():
    import threading
    from src.input.input_driver import InputDriver

    clock = {"t": 1.0}
    sent = []

    class Backend:
        def send(self, physical, down):
            sent.append((physical, down, round(clock["t"], 6)))

    d = InputDriver({"left": "LEFT", "right": "RIGHT"}, Backend(), gate=lambda: True, exclusive=True,
                    sleep=lambda s: clock.__setitem__("t", clock["t"] + max(0.0, s)),
                    clock=lambda: clock["t"])
    d.holds = HoldSampler({"direction_reverse_gap": [55, 82, 145]}, rng=random.Random(13))
    gaps = []
    for i in range(25):
        t0 = 1.0 + i * 2.0
        clock["t"] = t0
        a, b = ("left", "right") if i % 2 == 0 else ("right", "left")
        d.key_down(a)
        clock["t"] = t0 + 0.1
        d.key_up(a)
        d.key_down(b)
        gaps.append((sent[-1][2] - (t0 + 0.1)) * 1000.0)
        d.key_up(b)
    assert min(gaps) >= 55.0 - 1e-6 and max(gaps) <= 145.0 + 1e-6
    assert len({round(g, 1) for g in gaps}) > 12

    cancel = threading.Event()
    d.key_down("left")
    clock["t"] += 0.1
    d.key_up("left")
    d._sleep = lambda dt: (clock.__setitem__("t", clock["t"] + dt), cancel.set())
    sent.clear()

    class Flag:
        def is_set(self):
            return cancel.is_set()
    d.key_down("right", cancel=Flag())
    assert sent == [] and "right" not in d.active


def test_new_default_humanize_ranges_are_valid():
    cfg = yaml.safe_load((ROOT / "config/default.yaml").read_text(encoding="utf-8"))
    s = HoldSampler.from_cfg(cfg["input"]["humanize"])
    assert s is not None
    r = s.ranges
    assert 50 <= r["direction_reverse_gap"][0] < r["direction_reverse_gap"][2] <= 200
    assert 35 <= r["rope_dir_gap"][0] < r["rope_dir_gap"][2] <= 180
    assert 250 <= r["climb_down_probe"][0] < r["climb_down_probe"][2] <= 550
    assert 100 <= r["jump_retry_wait"][0] < r["jump_retry_wait"][2] <= 350
    assert 60 <= r["rope_repress"][0] < r["rope_repress"][2] <= 250
    assert 10 <= r["tap_interval_jitter"][0] < r["tap_interval_jitter"][2] <= 200
    assert 380 <= r["cast_recovery_cap"][0] < r["cast_recovery_cap"][2] <= 660
    assert 380 <= r["knockback_hold"][0] < r["knockback_hold"][2] <= 800
    assert 200 <= r["teleport_miss_probe"][0] < r["teleport_miss_probe"][2] <= 400
    # 空怪松键工具侧下限 ≥140ms（叠加双机采集卡 ~40ms ≥180ms 真人红线）
    rel = cfg["combat"]["release_reaction"]["delay_ms"]
    assert rel[0] >= 140 and rel[0] < rel[1] < rel[2]
    # 角色「林皇」冰咆哮收招配置已补齐
    lin = yaml.safe_load((ROOT / "config/characters/林皇.yaml").read_text(encoding="utf-8"))
    assert lin["skills"]["wz_2211002"]["cast_recovery_ms"] == 780


def test_lie_detector_sample_resume_delay_respects_extra_and_zero_base():
    from types import SimpleNamespace
    from src.anticheat.control import LieDetectorControl

    owner = SimpleNamespace()
    # resume_delay_s == 0 stays 0 (does not add extra)
    assert LieDetectorControl._sample_resume_delay(
        owner, {"resume_delay_s": 0.0, "resume_delay_extra_s": [0.0, 0.45, 1.35]}
    ) == 0.0
    # scalar + extra adds right-skewed delay in [base, base + hi]
    delays = [
        LieDetectorControl._sample_resume_delay(
            owner, {"resume_delay_s": 2.0, "resume_delay_extra_s": [0.0, 0.45, 1.35]}
        )
        for _ in range(30)
    ]
    assert all(2.0 <= d <= 3.35 for d in delays) and len({round(d, 3) for d in delays}) > 10


def test_cast_recovery_cap_and_knockback_hold_are_randomized():
    from src.combat.cast import CastController
    from src.common.config import load_config
    from tests.combat.test_combat import Driver, mob, perception

    cfg = load_config()
    cfg["skills"]["wz_test"] = dict(cfg["skills"]["thunderbolt"], cast_recovery_ms=780)
    cfg["combat"]["skill"] = "wz_test"

    class RecDriver(Driver):
        def __init__(self):
            super().__init__()
            self.until = []

        def hold_movement_until(self, t):
            self.until.append(t)

    now = [10.0]
    drv = RecDriver()
    drv.holds = HoldSampler.from_cfg(cfg["input"]["humanize"], rng=random.Random(31))
    caster = CastController(drv, cfg, clock=lambda: now[0])
    caps = []
    for i in range(25):
        t0 = 10.0 + i * 3.0
        now[0] = t0
        assert caster.cast(perception([mob()]))["ok"]
        # 按住 0.80s > 0.78s，剩余 0.76s 必触发 cap 截断
        now[0] = t0 + 0.80
        caster.release("no_target")
        caps.append(round((drv.until[-1] - (t0 + 0.80)) * 1000, 1))
    # cap=[420,505,610] + jitter=[15,35,90] -> 不再死堆 520ms
    assert min(caps) >= 435.0 and max(caps) <= 700.0
    assert len(set(caps)) > 12

    # 击退短暂离地宽限也随 knockback_hold 随机化（不再固定 500ms）
    kb_limits = []
    air = perception([mob()])
    air["pose"]["grounded"] = False
    for i in range(25):
        t0 = 100.0 + i * 3.0
        now[0] = t0
        assert caster.cast(perception([mob()]))["ok"]
        now[0] = t0 + 0.1
        caster.maintain(air)
        kb_limits.append(round(caster._airborne_limit_s * 1000, 1))
        caster.release("test")
    assert min(kb_limits) >= 420.0 and max(kb_limits) <= 700.0 and len(set(kb_limits)) > 12


def test_fitts_seconds_and_clean_follow_quick_pause_are_bounded():
    import math
    from src.anticheat.clean_follow import CleanFollowFilter
    from src.anticheat.human_path import fitts_seconds

    rng = random.Random(42)
    base = 0.16 + 0.11 * math.log2(1.0 + 400.0 / 30.0)
    vals = [fitts_seconds(400.0, rng) for _ in range(2000)]
    assert min(vals) >= base * 0.72 - 1e-9 and max(vals) <= base * 1.48 + 1e-9

    f = CleanFollowFilter(rng=random.Random(42))
    durs = []
    for i in range(200):
        f._enter_pause(float(i), quick=True)
        durs.append((f._pause_until - float(i)) * 1000.0)
    assert min(durs) >= 50.0 and max(durs) <= 98.0
    assert statistics.mean(durs) > statistics.median(durs)

