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
