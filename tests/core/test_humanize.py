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
    assert r["teleport_lead"][2] <= 20                        # 超过 20ms 会先走出去
    assert r["facing"][0] >= cfg["input"]["min_direction_hold_ms"]
    assert r["facing"][2] < cfg["motion"]["pulse_on_ms"]      # 转身点按不能产生位移
    assert r["teleport_gap"][0] >= 610 + 100                  # 11-14 实测 560ms 被吞、≥610 全成功，再留余量
    assert r["min_direction"][0] >= cfg["input"]["min_direction_hold_ms"]
    assert r["min_direction"][2] < cfg["motion"]["pulse_on_ms"]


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
