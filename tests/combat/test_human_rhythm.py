"""长时慢变节律漂移与安全间隙微停顿（12-04，P1-5 [H7]）。"""
import random

from src.combat.human_rhythm import HumanRhythm
from src.input.humanize import HoldSampler


def test_rhythm_drift_scales_non_attack_and_respects_sampler_bounds():
    r = HumanRhythm({"drift": {"interval_s": [60, 120, 200]}}, now=0.0, rng=random.Random(3))
    holds = HoldSampler({"teleport": [50, 62, 95], "release": [140, 160, 240]}, rng=random.Random(4))
    react = HoldSampler({"sudden": [110, 165, 310]}, rng=random.Random(5))

    class Drv:
        pass

    class Caster:
        pass

    drv, caster = Drv(), Caster()
    drv.holds = holds
    caster.release_reaction = holds
    caster.reaction = type("R", (), {"sampler": react})()

    scales = []
    for t in range(180, 5 * 3600, 180):
        evs = r.tick(float(t), safe_to_start=False, urgent_wake=False)
        r.apply_scales(drv, caster)
        if any(e["kind"] == "rhythm_drift" for e in evs):
            scales.append((r.scale, r.attack_scale))
    assert len(scales) >= 5
    # 进攻首拍漂移严格封顶 1.12x，非进攻节律在 [0.95, 1.32] 内自然起伏且后半程体现轻度疲劳
    assert all(0.95 <= s <= 1.32 for s, _ in scales)
    assert all(0.96 <= a <= 1.12 for _, a in scales)
    half = len(scales) // 2
    assert sum(s for s, _ in scales[half:]) / len(scales[half:]) > sum(s for s, _ in scales[:half]) / half
    # 即使在最高疲劳倍率下，HoldSampler 也绝不越出 [lo, hi] 安全边界
    holds.scale = 1.32
    vals = [holds.seconds("teleport", 0.062) * 1000 for _ in range(500)]
    assert min(vals) >= 50.0 and max(vals) <= 95.0


def test_micro_break_waits_for_safe_gap_and_interrupts_on_urgent_mob():
    r = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [10, 15, 25],
            "short_duration_s": [5, 8, 15],
            "long_interval_s": [3600, 5400, 8400],
            "long_duration_s": [25, 50, 110],
        }
    }, now=0.0, rng=random.Random(7))
    # 战斗正忙：到点也不触发微停顿
    assert r.tick(30.0, safe_to_start=False, urgent_wake=False) == []
    assert not r.in_break
    # 进入安全间隙：须连续空怪满 min_empty_s（默认 0.4s）才切入，滤掉单帧闪烁
    assert r.tick(31.0, safe_to_start=True, urgent_wake=False) == []
    assert not r.in_break
    evs = r.tick(31.5, safe_to_start=True, urgent_wake=False)
    assert r.in_break and any(e["kind"] == "micro_break_start" and e["tier"] == "short" for e in evs)
    # 中途怪进框（urgent_wake=True）：立刻提前打断恢复打怪
    evs2 = r.tick(33.5, safe_to_start=False, urgent_wake=True)
    assert not r.in_break
    end = next(e for e in evs2 if e["kind"] == "micro_break_end")
    assert end["interrupted"] is True and end["actual_s"] == 2.0


def test_wave_aligned_start_and_max_wait_fallback():
    r = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [10, 15, 25],
            "short_duration_s": [3, 6, 12],
            "long_interval_s": [3600, 5400, 8400],
            "wave_min_left_s": 3.0,
            "wave_max_left_s": 5.5,
            "wave_max_wait_s": 10.0,
            "min_empty_s": 0.4,
        }
    }, now=0.0, rng=random.Random(11))
    # 离下一轮 7s 刷新只剩 1.2s，或刚到回绕区 6.9s（新波即将出现）：都不切入停顿
    assert r.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=1.2) == []
    assert r.tick(30.5, safe_to_start=True, urgent_wake=False, wave_left_s=1.2) == []
    assert r.tick(31.0, safe_to_start=True, urgent_wake=False, wave_left_s=6.9) == []
    assert not r.in_break
    # 刚清完新一波，离下次刷新还有 4.5s（落在 [3.0, 5.5]）：立即切入
    evs = r.tick(34.0, safe_to_start=True, urgent_wake=False, wave_left_s=4.5,
                 start_pose={"x": 500.0, "feet_y": 200.0, "platform": 1, "grounded": True})
    assert r.in_break
    start = next(e for e in evs if e["kind"] == "micro_break_start")
    assert start["wave_left_s"] == 4.5

    # 验证危险区禁入与次优相位超时兜底：
    # 距刷怪不足 wave_danger_left_s(2.5s) 即使超过 wave_max_wait_s 也绝不硬停；2.7s 次优相位超时后可切入
    r2 = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [10, 15, 25],
            "short_duration_s": [3, 6, 12],
            "long_interval_s": [3600, 5400, 8400],
            "wave_min_left_s": 3.0,
            "wave_max_left_s": 5.5,
            "wave_danger_left_s": 2.5,
            "wave_max_wait_s": 10.0,
            "min_empty_s": 0.4,
        }
    }, now=0.0, rng=random.Random(11))
    assert r2.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=0.4) == []
    assert r2.tick(45.0, safe_to_start=True, urgent_wake=False, wave_left_s=0.4) == []
    assert not r2.in_break
    assert r2.tick(46.0, safe_to_start=True, urgent_wake=False, wave_left_s=2.7) == []
    assert r2.tick(55.0, safe_to_start=True, urgent_wake=False, wave_left_s=2.7) == []
    evs2 = r2.tick(57.0, safe_to_start=True, urgent_wake=False, wave_left_s=2.7)
    assert r2.in_break and any(e["kind"] == "micro_break_start" for e in evs2)


def test_long_break_quick_retry_on_early_wake_and_ungrounded_debounce():
    r = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [3600, 5400, 7200],
            "long_interval_s": [10, 15, 25],
            "long_duration_s": [12, 16, 25],
            "long_retry_gap_s": [180, 300, 480],
            "long_retry_min_s": 3.0,
            "min_empty_s": 0.0,
            "wake_ungrounded_s": 0.25,
        }
    }, now=0.0, rng=random.Random(19))
    pose = {"x": 500.0, "feet_y": 200.0, "platform": 1, "grounded": True, "rope": None}
    evs = r.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=4.5, start_pose=pose)
    assert r.in_break and any(e["tier"] == "long" for e in evs)
    # 单帧 grounded=False 抖动（仅 0.1s）不立刻秒醒，连续满 0.25s 才唤醒
    assert r.evaluate_wake({**pose, "grounded": False}, [], now=30.5) is None
    assert r.evaluate_wake({**pose, "grounded": False}, [], now=30.6) is None
    assert r.evaluate_wake({**pose, "grounded": False}, [], now=30.8) == "ungrounded"
    # 实际只歇了 1.2s 被打断：长休息应重排到 3~8 分钟后补歇，而不是等 1 小时
    end_evs = r.tick(31.2, safe_to_start=False, urgent_wake=True, wake_reason="ungrounded")
    assert any(e["kind"] == "micro_break_end" and e["interrupted"] for e in end_evs)
    assert 31.2 + 180.0 <= r._next_long_at <= 31.2 + 480.0


def test_threat_tiered_wake_ignores_distant_mobs_and_catches_real_threats():
    r = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [10, 15, 25],
            "short_duration_s": [5, 8, 12],
            "long_interval_s": [3600, 5400, 8400],
            "min_empty_s": 0.0,
            "wake_proximity_px": 55.0,
            "wake_vertical_px": 60.0,
            "wake_knockback_px": 25.0,
            "wake_crowd_count": 3,
        }
    }, now=0.0, rng=random.Random(13))
    pose = {"x": 500.0, "feet_y": 200.0, "platform": 2, "grounded": True, "rope": None}
    r.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=4.5, start_pose=pose)
    assert r.in_break

    # 远端 1~2 只新刷怪（±120px）以及异层怪（dy=120px）：不打断停顿
    distant = [{"world": (620.0, 200.0)}, {"world": (520.0, 320.0)}]
    assert r.evaluate_wake(pose, distant, flower_due=False) is None

    # 吃花到期：最高优先级唤醒
    assert r.evaluate_wake(pose, [], flower_due=True) == "flower_due"
    # 同层贴身（dx=50 <= 55）：立刻唤醒
    assert r.evaluate_wake(pose, [{"world": (550.0, 200.0)}]) == "proximity"
    # 框内堆积 >= 3 只（即使都在远端）：立刻唤醒
    assert r.evaluate_wake(pose, [{"world": (620.0, 200.0)}, {"world": (380.0, 200.0)}, {"world": (650.0, 200.0)}]) == "crowd"
    # 被怪撞退（dx=30 >= 25）：立刻唤醒
    assert r.evaluate_wake({**pose, "x": 530.0}, []) == "knockback"
    # 离地/跌落：立刻唤醒
    assert r.evaluate_wake({**pose, "grounded": False}, []) == "ungrounded"
    assert r.evaluate_wake({**pose, "platform": 5}, []) == "platform_changed"

    # 走完自然时长：reason == "natural"，interrupted == False
    evs = r.tick(50.0, safe_to_start=False, urgent_wake=False)
    assert not r.in_break
    end = next(e for e in evs if e["kind"] == "micro_break_end")
    assert end["interrupted"] is False and end["reason"] == "natural"


def test_long_break_ignores_same_platform_combat_but_keeps_three_safety_floors():
    r = HumanRhythm({
        "micro_breaks": {
            "short_interval_s": [3600, 5400, 7200],
            "long_interval_s": [10, 15, 25],
            "long_duration_s": [10, 16, 28],
            "min_empty_s": 0.0,
            "wake_ungrounded_s": 0.25,
            "long_ignore_combat_wake": True,
        }
    }, now=0.0, rng=random.Random(29))
    pose = {"x": 500.0, "feet_y": 200.0, "platform": 1, "grounded": True, "rope": None}
    evs = r.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=4.2, wave_period_s=7.05, start_pose=pose)
    assert r.in_break and r.break_state is not None and r.break_state["tier"] == "long"
    assert any(e["kind"] == "micro_break_start" and e["wave_period_s"] == 7.05 for e in evs)

    # 长休息期间同平台被怪撞飞、贴身、大量堆怪：一律继续发呆不打断
    crowd_and_close = [{"world": (505.0 + i * 5.0, 200.0)} for i in range(6)]
    assert r.evaluate_wake({**pose, "x": 585.0}, crowd_and_close, flower_due=False, now=35.0) is None

    # 三条最低安全底线：吃花到期、换台跌落、挂绳/持续离地必须立刻唤醒
    assert r.evaluate_wake(pose, [], flower_due=True, now=35.1) == "flower_due"
    assert r.evaluate_wake({**pose, "platform": 2}, [], flower_due=False, now=35.2) == "platform_changed"
    assert r.evaluate_wake({**pose, "rope": 1}, [], flower_due=False, now=35.3) == "ungrounded"
    assert r.evaluate_wake({**pose, "grounded": False}, [], flower_due=False, now=35.4) is None
    assert r.evaluate_wake({**pose, "grounded": False}, [], flower_due=False, now=35.7) == "ungrounded"


def test_long_break_duration_skips_wave_and_never_exceeds_two_wave_periods():
    for period, left in ((7.05, 4.2), (5.5, 3.2), (9.0, 4.5)):
        durs = []
        for seed in range(120):
            r = HumanRhythm({
                "micro_breaks": {
                    "short_interval_s": [3600, 5400, 7200],
                    "long_interval_s": [10, 15, 25],
                    "long_duration_s": [10.0, 16.0, 28.0],
                    "long_max_waves": 2.0,
                    "min_empty_s": 0.0,
                }
            }, now=0.0, rng=random.Random(seed))
            evs = r.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=left, wave_period_s=period)
            start = next(e for e in evs if e["kind"] == "micro_break_start")
            durs.append(start["planned_s"])
        # 严格跳过第一波刷怪，且绝不超过 2 个刷怪周期
        assert all(d > left + 0.3 * period for d in durs)
        assert all(d <= round(2.0 * period, 2) + 1e-6 for d in durs)
        # 醒来时机自然散布在第二波前后，不钉死在同一秒
        second_wave = left + period
        assert any(d < second_wave for d in durs) and any(d > second_wave for d in durs)
        assert max(durs) - min(durs) > 1.5
