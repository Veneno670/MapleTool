import json
from types import SimpleNamespace

import pytest


def test_follower_without_smoother_moves_to_raw_point(tmp_path, monkeypatch):
    """mouse_smoothing.enabled: false：直接发跟踪器原始点，target 与 smoothed 相同。"""
    import src.anticheat.mouse as mouse_mod
    from src.anticheat.mouse import MouseFollower
    clock = iter([0.0, 1 / 45])
    monkeypatch.setattr(mouse_mod.time, "perf_counter", lambda: next(clock, 2 / 45))
    moves = []
    backend = SimpleNamespace(key_down=lambda name: False, client_to_screen=lambda h, x, y: (x, y),
                              move=lambda x, y: moves.append((x, y)))
    f = MouseFollower(lambda: 1, lambda: True, "F7", backend, tmp_path, None)
    f.begin()
    f.follow(100, 100)
    f.follow(110, 100)
    f.end()
    assert moves == [(100, 100), (110, 100)]
    rows = [json.loads(l) for l in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()][1:]
    assert rows[1]["target"] == [110, 100] and rows[1]["smoothed"] == [110, 100]


@pytest.mark.parametrize("mode", ["clean_follow", "human_pursuit"])
def test_each_mode_drives_follower_end_to_end(mode, tmp_path, monkeypatch):
    """两种可选模式都按配置建出、接进 MouseFollower：双机式后端（光标 = 上次发出的点），
    开局从远处滑入，之后跟住一个绕圈移动的目标，发送整数点并写跟随记录。"""
    import math
    import src.anticheat.mouse as mouse_mod
    from src.anticheat.mouse import MouseFollower
    from src.core import ConsoleCore
    smoother = ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": mode}})
    state = {"time": 0.0, "cursor": (900, 700)}
    moves = []

    def move(x, y):
        moves.append((x, y))
        state["cursor"] = (x, y)
    backend = SimpleNamespace(cursor=lambda: state["cursor"], key_down=lambda k: False, move=move,
                              client_to_screen=lambda h, x, y: (x + 100, y + 50))
    monkeypatch.setattr(mouse_mod.time, "perf_counter", lambda: state["time"])
    f = MouseFollower(lambda: 1, lambda: True, "F7", backend, tmp_path, smoother)
    f.begin()
    errors = []
    for i in range(300):                         # 52Hz 跟 5.8 秒
        state["time"] = i / 52
        tx, ty = 500 + 120 * math.cos(i / 52), 300 + 80 * math.sin(i / 52)
        assert f.follow(tx, ty)
        errors.append(math.dist(state["cursor"], (tx + 100, ty + 50)))
    f.end()
    assert moves and all(isinstance(v, int) for m in moves for v in m)
    assert errors[0] > 100                        # 开局不瞬移到目标上
    assert max(errors[150:]) < 28                 # 之后稳定跟在安全包络内（含真人微停与脉冲）
    rows = [json.loads(l) for l in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()][1:]
    assert len(rows) == 300


def test_core_builds_smoother_from_config():
    from src.core import ConsoleCore
    from src.anticheat.clean_follow import CleanFollowFilter
    from src.anticheat.human_mouse import HumanPursuitFilter
    assert isinstance(ConsoleCore._lie_mouse_smoother({}), CleanFollowFilter)
    assert isinstance(ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "human_pursuit"}}),
                      HumanPursuitFilter)
    assert ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"enabled": False}}) is None
    with pytest.raises(ValueError, match="滤波模式"):           # 11-29 one_euro 已删除
        ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "one_euro"}})


def test_high_freq_pacer_fills_gaps_between_slow_vision_frames(tmp_path):
    """视觉帧率降到 20Hz 时，send_hz=120 高频补帧线程持续发出平滑中间点，轨迹单调递增且结束即停。"""
    import random
    import threading
    import time
    from src.anticheat.clean_follow import CleanFollowFilter
    from src.anticheat.mouse import MouseFollower

    lock = threading.Lock()
    state = {"cursor": (400, 300)}
    moves = []

    def move(x, y):
        with lock:
            moves.append((time.perf_counter(), x, y))
            state["cursor"] = (x, y)

    backend = SimpleNamespace(
        cursor=lambda: state["cursor"],
        key_down=lambda k: False,
        move=move,
        client_to_screen=lambda h, x, y: (x + 100, y + 50),
    )
    smoother = CleanFollowFilter(rng=random.Random(11), still_px=0)
    follower = MouseFollower(lambda: 1, lambda: True, "F7", backend, tmp_path, smoother, send_hz=120.0)
    follower.begin()
    try:
        # 模拟 20Hz（每 50ms 一帧）低帧率匀速移动目标，共 0.45 秒（9 帧视觉观测）
        t0 = time.perf_counter()
        for i in range(9):
            elapsed = time.perf_counter() - t0
            assert follower.follow(300.0 + 260.0 * elapsed, 250.0 + 90.0 * elapsed)
            time.sleep(0.05)
    finally:
        follower.end()

    count_after_end = len(moves)
    time.sleep(0.03)
    assert len(moves) == count_after_end                  # end() 后绝不再发点

    rows = [json.loads(l) for l in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()][1:]
    paced_rows = [r for r in rows if r.get("paced")]
    assert len(paced_rows) >= 15                          # 视觉只有 9 帧，高频补帧显著加密
    ts = [r["t"] for r in rows]
    assert ts == sorted(ts)                               # 时间戳严格单调不倒退
    for r in rows:
        ox = r["screen"][0] - r["smoothed"][0]
        oy = r["screen"][1] - r["smoothed"][1]
        assert abs(ox - 100.0) <= 1.0 and abs(oy - 50.0) <= 1.0  # screen - smoothed 始终对齐客户区偏移


def test_high_freq_pacer_respects_reaction_delay_and_disconnect(tmp_path):
    """开局反应延迟内不发点；硬件在补帧线程中断开也不死锁且立即停止。"""
    import random
    import time
    from src.anticheat.clean_follow import CleanFollowFilter
    from src.anticheat.mouse import MouseFollower
    from src.input.input_driver import InputBlocked

    moves = []
    backend = SimpleNamespace(
        cursor=lambda: (400, 300),
        key_down=lambda k: False,
        move=lambda x, y: moves.append((x, y)),
        client_to_screen=lambda h, x, y: (x, y),
    )
    smoother = CleanFollowFilter(rng=random.Random(2), still_px=0)
    follower = MouseFollower(lambda: 1, lambda: True, "F7", backend, None, smoother, send_hz=120.0)
    follower.reaction = lambda: 0.12
    follower.begin()
    try:
        assert follower.follow(500.0, 300.0) is False
        time.sleep(0.05)
        assert moves == []                                # 反应延迟期间补帧线程绝不提前动手
    finally:
        follower.end()

    # 补帧线程发送时触发串口断开回调 -> interrupt() 不死锁
    holder = {}
    calls = {"n": 0}

    class FlakyBackend:
        def __init__(self):
            self._cur = (200, 200)

        def cursor(self):
            return self._cur

        def client_to_screen(self, h, x, y):
            return (x, y)

        def key_down(self, k):
            return False

        def move(self, x, y):
            calls["n"] += 1
            self._cur = (x, y)
            if calls["n"] >= 2:
                holder["f"].interrupt("串口断开")
                raise InputBlocked("ESP32 已断开")

    f2 = MouseFollower(lambda: 1, lambda: True, "F7", FlakyBackend(), None,
                       CleanFollowFilter(rng=random.Random(3), still_px=0), send_hz=120.0)
    holder["f"] = f2
    f2.begin()
    try:
        f2.follow(450.0, 200.0)
        deadline = time.perf_counter() + 0.5
        while not (f2.interrupted and f2.last_error) and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert f2.interrupted and "断开" in f2.last_error
    finally:
        f2.end()
