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
    # 进攻首拍漂移严格封顶 1.10x，非进攻节律在 [0.92, 1.28] 内自然起伏
    assert all(0.92 <= s <= 1.28 for s, _ in scales)
    assert all(0.96 <= a <= 1.10 for _, a in scales)
    # 即使在最高疲劳倍率下，HoldSampler 也绝不越出 [lo, hi] 安全边界
    holds.scale = 1.28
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

    # 验证超时兜底：若连续等满 wave_max_wait_s 仍无干净波次，也要切入不饿死
    r2 = HumanRhythm({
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
    assert r2.tick(30.0, safe_to_start=True, urgent_wake=False, wave_left_s=1.0) == []
    assert r2.tick(30.5, safe_to_start=True, urgent_wake=False, wave_left_s=1.0) == []
    assert r2.tick(39.0, safe_to_start=True, urgent_wake=False, wave_left_s=1.0) == []
    evs2 = r2.tick(41.0, safe_to_start=True, urgent_wake=False, wave_left_s=1.0)
    assert r2.in_break and any(e["kind"] == "micro_break_start" for e in evs2)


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
