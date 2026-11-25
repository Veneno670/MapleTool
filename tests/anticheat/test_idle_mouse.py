import math
import random
import time

from src.anticheat.idle_mouse import HumanMover, IdleMouse


class _Mouse:
    """客户区 = 屏幕坐标偏移 (100, 50)；cursor() 返回上一次发出的点（像双机的 Esp32Mouse）。"""

    def __init__(self, cursor=None):
        self.moves, self.keys, self.flushes = [], set(), 0
        self._cursor = cursor

    def client_to_screen(self, hwnd, x, y):
        return None if not hwnd else (x + 100, y + 50)

    def cursor(self):
        return self._cursor

    def move(self, sx, sy):
        self.moves.append((sx, sy))
        self._cursor = (sx, sy)

    def key_down(self, name):
        return name in self.keys

    def flush(self):
        self.flushes += 1


def _mover(backend, seed=1):
    clock = {"t": 0.0}
    return HumanMover(backend, random.Random(seed), sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                      clock=lambda: clock["t"]), clock


def test_path_is_smooth_bounded_and_ends_on_target():
    m, _ = _mover(_Mouse())
    for seed in range(20):
        m.rng = random.Random(seed)
        path = m.path((100, 100), (700, 400))
        ts = [p[0] for p in path]
        assert ts == sorted(ts) and path[-1][1:] == (700, 400)
        assert 0.35 < ts[-1] < 1.4                                   # 670px 约 0.65s，带随机
        steps = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(path, path[1:])]
        assert max(steps) < 60                                       # 没有一步跳过去
        assert math.hypot(path[0][1] - 100, path[0][2] - 100) < 15   # 从起点附近出发（起步慢）


def test_move_can_be_cancelled_midway():
    b = _Mouse()
    m, _ = _mover(b)
    count = {"n": 0}

    def cancelled():
        count["n"] += 1
        return count["n"] > 5
    assert not m.move((0, 0), (800, 0), cancelled)
    assert 0 < len(b.moves) <= 5 and b.moves[-1][0] < 800


def _idle(cursor=None, player=None, following=False, allowed=True, busy=False, seed=3):
    b = _Mouse(cursor)
    idle = IdleMouse(b, lambda: 7, lambda: allowed, lambda: busy, lambda: following, lambda: player,
                     {"stage": {"delay_s": [0, 0]}}, rng=random.Random(seed))
    idle.mover.sleep = lambda s: None
    return idle, b


def test_wander_from_known_position_moves_smoothly_inside_region_away_from_player():
    for seed in range(15):
        idle, b = _idle(cursor=(700, 400), player=(800, 400), seed=seed)
        assert idle.wander_once()
        assert len(b.moves) > 5 and b.flushes == 1
        x, y = b.moves[-1][0] - 100, b.moves[-1][1] - 50
        assert 300 <= x <= 1300 and 140 <= y <= 620
        assert math.hypot(x - 800, y - 360) >= 200


def test_unknown_position_is_placed_once_then_moves_are_smooth():
    idle, b = _idle(cursor=None)
    assert idle.wander_once() and len(b.moves) == 1 and idle.jumps == 1
    assert idle.wander_once() and len(b.moves) > 2 and idle.jumps == 1


def test_wander_stops_when_lie_detector_becomes_busy():
    idle, b = _idle(cursor=(400, 300), busy=True)
    assert not idle.wander_once() and b.moves == []


def test_stage_moves_near_center_but_not_onto_target():
    for seed in range(15):
        idle, b = _idle(cursor=(1200, 600), seed=seed)
        assert idle.stage()
        x, y = b.moves[-1][0] - 100, b.moves[-1][1] - 50
        assert 55 <= math.hypot(x - 682, y - 365) <= 145


def test_stage_yields_to_follower_once_game_starts():
    idle, b = _idle(cursor=(1200, 600), following=True)
    assert not idle.stage() and b.moves == []


def test_follower_waits_reaction_time_then_slides_from_known_cursor():
    from src.anticheat.human_mouse import HumanPursuitFilter
    from src.anticheat.mouse import MouseFollower
    b = _Mouse(cursor=(882, 465))          # 目标客户区 (682, 365) = 屏幕 (782, 415)，光标在它右下约 141px
    f = MouseFollower(lambda: 7, lambda: True, "F7", b, smoother=HumanPursuitFilter(random.Random(0)))
    f.reaction = lambda: 0.05
    f.begin()
    assert not f.follow(682, 365) and b.moves == []                  # 反应时间内不动
    time.sleep(0.06)
    assert f.follow(682, 365)
    first = b.moves[0]
    assert 0 < math.hypot(first[0] - 882, first[1] - 465) <= 60      # 从光标处滑出一步，不是直接跳到目标 (782, 415)
    f.end()
    assert b.flushes == 1


def test_esp32_mouse_remembers_last_position_across_restarts(tmp_path):
    from src.input.esp32_hid import Esp32Mouse

    class Dev:
        def move(self, x, y):
            pass
    store = tmp_path / "mouse_position.json"
    m = Esp32Mouse(Dev(), screen_size=(1920, 1080), client_origin=lambda: (0, 0), store=store)
    assert m.cursor() is None
    m.move(640, 360)
    m.move(650, 370)
    m.flush()
    again = Esp32Mouse(Dev(), screen_size=(1920, 1080), client_origin=lambda: (0, 0), store=store)
    assert again.cursor() == (650, 370)
    other = Esp32Mouse(Dev(), screen_size=(2560, 1440), client_origin=lambda: (0, 0), store=store)
    assert other.cursor() is None                                    # 屏幕变了不用旧坐标
