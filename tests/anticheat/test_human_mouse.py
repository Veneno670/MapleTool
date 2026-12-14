import json
import math
import random
from types import SimpleNamespace

import numpy as np
import pytest

from src.anticheat.human_mouse import HumanPursuitFilter
from src.anticheat.mouse import MouseFollower


def test_stationary_target_rests_and_drift_is_bounded():
    f = HumanPursuitFilter(random.Random(42))
    points = [f.step((100, 200), i / 60) for i in range(600)]
    assert max(math.dist(p, (100, 200)) for p in points) < 3
    assert np.linalg.norm(f.drift) <= 1.5


def test_moving_target_tracks_and_output_stays_finite():
    f = HumanPursuitFilter(random.Random(42))
    errors = []
    for i in range(600):
        target = (300 + 120 * math.sin(i / 30), 200 + 80 * math.cos(i / 30))
        point = f.step(target, i / 60)
        assert all(math.isfinite(v) for v in point)
        assert np.linalg.norm(f.drift) <= 5.0 + 1e-9
        errors.append(math.dist(point, target))
    assert max(errors[30:]) < 25


def test_entry_uses_cursor_without_teleport_or_sleep(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda *a: pytest.fail("逐帧滤波不可等待"))
    f = HumanPursuitFilter(random.Random(42))
    point = f.step((500, 0), 0, cursor=(0, 0))
    assert 0 < point[0] < 100
    for i in range(1, 60):
        point = f.step((500, 0), i / 60, cursor=point)
    assert math.dist(point, (500, 0)) < 3
    f.reset()
    point = f.step((30, 0), 1, cursor=(0, 0))
    assert 0 < point[0] <= 30  # 原版 48px 最小进场步长会越过此目标


def test_pause_and_new_round_clear_old_velocity_and_use_actual_cursor():
    f = HumanPursuitFilter(random.Random(42))
    f.step((100, 100), 0)
    f.step((200, 100), 1 / 60)
    point = f.step((400, 100), 1, cursor=(0, 100))
    assert 0 < point[0] < 100
    # 新一轮：漂移清零、从实际光标开始一段滑行（11-26），速度只来自这一小步
    assert np.array_equal(f.drift, [0, 0]) and f.glide is not None and np.linalg.norm(f.velocity) < 100
    assert f.step((999, 999), 1) == point
    f.reset()
    assert f.step((10, 20), 2) == (10, 20)


def _follower(tmp_path, monkeypatch):
    import src.anticheat.mouse as module
    state = {"time": 0.0, "cursor": (-300, 50), "allowed": True, "key": False, "valid": True}
    moves = []
    def move(x, y):
        moves.append((x, y))
        state["cursor"] = (x, y)
    backend = SimpleNamespace(
        cursor=lambda: state["cursor"], key_down=lambda k: state["key"], move=move,
        client_to_screen=lambda h, x, y: (x - 300, y + 50) if state["valid"] else None)
    monkeypatch.setattr(module.time, "perf_counter", lambda: state["time"])
    f = MouseFollower(lambda: 7, lambda: state["allowed"], backend=backend,
                      trace_dir=tmp_path, smoother=HumanPursuitFilter(random.Random(42)))
    f.begin()
    return f, state, moves


def _follow_until_moved(f, state, x, y, frames=20):
    """进场滑行起步很慢，第一帧可能还不到 1px（不发移动）：往前推时间直到发出第一次移动。"""
    for _ in range(frames):
        f.follow(x, y)
        if f.status()["moves"]:
            return True
        state["time"] += 0.04
    return False


def test_follower_converts_coordinates_once_and_traces_client_position(tmp_path, monkeypatch):
    f, state, moves = _follower(tmp_path, monkeypatch)
    assert _follow_until_moved(f, state, 500, 0)
    assert -300 < moves[0][0] < -200  # 负坐标副屏；从实际光标开始滑入
    assert f.smoother.prev_target_raw.tolist() == [200, 50]
    f.end()
    rows = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text().splitlines()]
    assert rows[1]["target"] == [500, 0]
    assert rows[1]["smoothed"][0] == pytest.approx(rows[1]["screen"][0] + 300, abs=0.5)
    assert not f.smoother.active_tracking


def test_follower_rechecks_gate_and_interrupts_until_next_round(tmp_path, monkeypatch):
    f, state, moves = _follower(tmp_path, monkeypatch)
    state["allowed"] = False
    assert not f.follow(500, 0) and not moves
    state["allowed"] = True
    state["valid"] = False
    assert not f.follow(500, 0) and not moves
    state["valid"] = True
    step = f.smoother.step
    def stop_during_compute(*a, **kw):
        point = step(*a, **kw)
        f.interrupt("test emergency stop")
        return point
    monkeypatch.setattr(f.smoother, "step", stop_during_compute)
    assert not f.follow(500, 0) and not moves
    monkeypatch.setattr(f.smoother, "step", step)
    assert not f.follow(500, 0)
    f.end()
    f.begin()
    assert _follow_until_moved(f, state, 500, 0)
    sent = len(moves)
    state["key"] = True
    assert not f.follow(500, 0)
    state["key"] = False
    state["time"] += 0.04
    assert not f.follow(500, 0) and len(moves) == sent


def test_closed_gate_during_compute_blocks_dispatch(tmp_path, monkeypatch):
    f, state, moves = _follower(tmp_path, monkeypatch)
    step = f.smoother.step
    def close_gate(*a, **kw):
        point = step(*a, **kw)
        state["allowed"] = False
        return point
    monkeypatch.setattr(f.smoother, "step", close_gate)
    assert not f.follow(500, 0) and not moves


def test_b_still_selectable_and_unknown_mode_is_rejected():
    # 11-29 默认改为 clean_follow；B（human_pursuit）保留可切回，验收前不删
    from src.core import ConsoleCore
    assert isinstance(ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "human_pursuit"}}),
                      HumanPursuitFilter)
    with pytest.raises(ValueError, match="滤波模式"):
        ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "typo"}})
