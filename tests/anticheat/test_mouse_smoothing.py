import math
from types import SimpleNamespace

from src.anticheat.mouse import MouseFollower
from src.anticheat.smoothing import OneEuroFilter2D, PursuitFilter


def test_first_point_passes_through_and_jitter_is_damped():
    f = OneEuroFilter2D()
    assert f(100, 200, 0.0) == (100.0, 200.0)
    xs = [f(100 + (2 if i % 2 else -2), 200, (i + 1) / 45)[0] for i in range(45)]
    assert max(abs(x - 100) for x in xs[5:]) < 1.0    # ±2px 来回抖动压到 1px 内


def test_fast_motion_follows_with_small_lag():
    f = OneEuroFilter2D()
    out = None
    for i in range(46):                                # 450px/s 匀速走 1 秒
        out = f(450 * i / 45, 0, i / 45)
    assert 450 - out[0] < 15


def test_stale_state_or_reset_restarts_from_new_point():
    f = OneEuroFilter2D()
    f(0, 0, 0.0)
    f(10, 0, 0.02)
    assert f(300, 300, 1.0) == (300.0, 300.0)          # 隔太久不沿用旧状态
    f.reset()
    assert f(5, 6, 1.01) == (5.0, 6.0)
    assert f(50, 60, 1.01) == (5.0, 6.0)               # 同一时刻重复调用不更新


def test_follower_moves_to_smoothed_point_and_traces_both(tmp_path, monkeypatch):
    import json
    import src.anticheat.mouse as mouse_mod
    clock = iter([0.0, 1 / 45])
    monkeypatch.setattr(mouse_mod.time, "perf_counter", lambda: next(clock, 2 / 45))
    moves = []
    backend = SimpleNamespace(key_down=lambda name: False, client_to_screen=lambda h, x, y: (x, y),
                              move=lambda x, y: moves.append((x, y)))
    f = MouseFollower(lambda: 1, lambda: True, "F7", backend, tmp_path, OneEuroFilter2D())
    f.begin()
    f.follow(100, 100)
    f.follow(110, 100)
    f.end()
    assert moves[0] == (100, 100) and 100 < moves[1][0] < 110
    rows = [json.loads(l) for l in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()][1:]
    assert rows[1]["target"] == [110, 100] and rows[1]["smoothed"][0] < 110


def test_core_builds_smoother_from_config():
    from src.core import ConsoleCore
    from src.anticheat.human_mouse import HumanPursuitFilter
    sm = ConsoleCore._lie_mouse_smoother({})
    assert isinstance(sm, HumanPursuitFilter)
    sm = ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "one_euro"}})
    assert isinstance(sm, PursuitFilter) and sm.deadzone_px == 1.5 and sm.lateral_speed == 0 and sm.entry_s == 0
    assert ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"enabled": False}}) is None
    sm = ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "one_euro", "min_cutoff_hz": 2, "beta": 0.1}})
    assert math.isclose(sm.min_cutoff, 2) and math.isclose(sm.beta, 0.1)


def test_deadzone_holds_when_target_still():
    f = PursuitFilter(deadzone_px=1.5, still_speed=60)
    assert f(100, 100, 0.0) == (100.0, 100.0)
    outs = {f(100 + (1 if i % 2 else -1), 100, (i + 1) / 45) for i in range(30)}
    assert outs == {(100.0, 100.0)}                     # ±1px 抖动不发任何移动
    for i in range(45):                                  # 真走起来就跟上
        out = f(100 + 300 * i / 45, 100, 1 + i / 45)
    assert out[0] > 350


def test_lateral_speed_limits_only_sideways_jitter():
    f = PursuitFilter(deadzone_px=0, lateral_speed=60, moving_speed=50)
    for i in range(30):                                  # 沿 x 匀速 300px/s，y 来回 ±4px
        out = f(300 * i / 45, 4 if i % 2 else -4, i / 45)
    assert abs(out[1]) < 3 and 300 * 29 / 45 - out[0] < 15


def test_entry_glides_from_cursor():
    f = PursuitFilter(deadzone_px=0, entry_s=0.1)
    assert f(100, 0, 0.0, origin=(0, 0)) == (0.0, 0.0)
    mid = f(100, 0, 0.05)
    assert 20 < mid[0] < 80
    assert f(100, 0, 0.12)[0] > 95
    f.reset()
    assert f(50, 50, 1.0) == (50.0, 50.0)               # 没有光标位置就直接跳
