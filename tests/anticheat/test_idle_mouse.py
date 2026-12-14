import math
import random
import time

from src.anticheat.human_path import HumanMover
from src.anticheat.idle_mouse import IdleMouse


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


def test_wander_only_while_patrolling_but_stage_still_works():
    # 11-27：停了巡逻 13 秒后还挪了 474px，用户当时在手动操作；测谎预告不巡逻时也照样就位
    idle, b = _idle(cursor=(400, 300))
    idle.patrolling = lambda: False
    assert not idle.wander_once() and b.moves == []
    assert idle.stage() and b.moves


def test_patrol_restart_marks_suspect():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(700, 400), real=[700, 400])
    check = CursorCheck(b, _Frames(), _SeqFinder([(700, 400)], [None]), sleep=lambda s: None)
    idle, clock = _idle_with(b, check)
    state = {"on": False}
    idle.patrolling = lambda: state["on"]
    assert not idle._note_resume()
    clock["t"] += 30.0
    state["on"] = True
    assert idle._note_resume() and check.suspect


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
    for _ in range(20):                                              # 滑行起步慢：第一帧可能不到 1px
        if b.moves:
            break
        time.sleep(0.02)
        f.follow(682, 365)
    first = b.moves[0]
    assert 0 < math.hypot(first[0] - 882, first[1] - 465) <= 60      # 从光标处滑出一步，不是直接跳到目标 (782, 415)
    f.end()
    assert b.flushes == 1


def test_esp32_mouse_remembers_last_position_across_restarts(tmp_path):
    from src.input.esp32_mouse import Esp32Mouse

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


def test_esp32_mouse_move_never_flushes_disk_in_hot_path(tmp_path):
    """12-03：60Hz 测谎跟随里 move() 绝不触发同步写盘（曾因 os.replace 阻塞 1.32s）；由 flush()/click() 落盘。"""
    import threading
    from src.input.esp32_mouse import Esp32Mouse

    class Dev:
        def move(self, x, y):
            pass

        def button(self, btn, down):
            pass

    store = tmp_path / "mouse_position.json"
    m = Esp32Mouse(Dev(), screen_size=(1920, 1080), client_origin=lambda: (0, 0), store=store)
    for i in range(60):
        m.move(600 + i, 350 + i)
    assert not store.exists()                                        # 热路径 move() 零写盘
    m.flush()
    assert store.exists()
    m.click(700, 420)
    again = Esp32Mouse(Dev(), screen_size=(1920, 1080), client_origin=lambda: (0, 0), store=store)
    assert again.cursor() == (700, 420)                              # click() 自动落盘
    # 多线程并发 flush 不抛竞争异常
    errors = []

    def worker(offset):
        try:
            for k in range(20):
                m.move(700 + offset + k, 420)
                m.flush()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i * 10,)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5)
    assert not errors


class _Finder:
    def __init__(self, point):
        self.point, self.calls = point, []

    def find(self, frame, near=None, radius=48):
        from src.capture.cursor import CursorHit
        self.calls.append(near)
        return None if self.point is None else CursorHit(self.point[0], self.point[1], 3.0, "glove")


class _ResyncMouse(_Mouse):
    def resync(self, point):
        self._cursor = point


class _Frames:
    """每取一次时间戳前进 0.05 秒（像采集卡 20 帧/秒地来新帧）。"""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.05
        return "frame", self.t


def test_cursor_check_corrects_drift_and_ignores_tiny_differences():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(700, 400))
    check = CursorCheck(b, _Frames(), _Finder((701, 401)), sleep=lambda s: None)
    rec = check.check("平时")
    assert rec["drift"] == 1.4 and not rec["corrected"] and b.cursor() == (700, 400)
    check.finder = _Finder((730, 380))
    rec = check.check("平时")
    assert rec["corrected"] and b.cursor() == (730, 380) and check.corrected == 1
    check.finder = _Finder(None)
    rec = check.check("平时")
    assert rec["seen"] is None and b.cursor() == (730, 380)


def test_cursor_check_waits_for_a_frame_taken_after_the_move():
    from src.anticheat.cursor_check import CursorCheck
    clock = {"t": 0.0}
    frames = {"pkt": ("old", 0.5)}

    def sleep(s):
        clock["t"] += s
        if clock["t"] >= 1.2:
            frames["pkt"] = ("new", 1.2)
    finder = _Finder((10, 10))
    seen = []
    finder.find = lambda frame, near=None, radius=48: seen.append(frame) or None
    check = CursorCheck(_ResyncMouse(cursor=(10, 10)), lambda: frames["pkt"], finder,
                        clock=lambda: clock["t"], sleep=sleep)
    check.check("平时", after=1.0, timeout=2.0)
    assert seen == ["new", "new"]                                  # 附近没有再整屏找，都用新帧
    assert check.check("平时", after=9.0, timeout=0.1) is None     # 等不到新帧：不核对


def test_follower_checks_cursor_once_while_waiting_reaction():
    from src.anticheat.mouse import MouseFollower
    b = _Mouse(cursor=(882, 465))
    f = MouseFollower(lambda: 7, lambda: True, "F7", b)
    calls = []
    f.reaction = lambda: 0.3
    f.verify = lambda: calls.append(1)
    f.begin()
    assert not f.follow(682, 365) and calls == []
    time.sleep(0.11)
    assert not f.follow(682, 365) and not f.follow(682, 365)
    assert calls == [1] and b.moves == []


def test_unknown_position_is_found_in_capture_then_moved_along_a_bezier_path():
    b = _ResyncMouse(cursor=None)
    b.locate = lambda near: (900, 500)
    idle = IdleMouse(b, lambda: 7, lambda: True, lambda: False, lambda: False, lambda: None,
                     {}, rng=random.Random(4))
    idle.mover.sleep = lambda s: None
    assert idle.wander_once()
    assert idle.jumps == 0 and idle.moves == 1 and len(b.moves) > 5      # 平滑路径，不是一步到位
    first = b.moves[0]
    assert math.hypot(first[0] - 900, first[1] - 500) < 30                # 从找到的光标处出发


def test_unknown_position_not_found_falls_back_to_a_single_placement():
    b = _ResyncMouse(cursor=None)
    b.locate = lambda near: None
    idle = IdleMouse(b, lambda: 7, lambda: True, lambda: False, lambda: False, lambda: None,
                     {}, rng=random.Random(4))
    assert idle.wander_once() and idle.jumps == 1 and len(b.moves) == 1


class _SeqFinder:
    """near 给出时按 near_points 依次返回，整屏找按 full_points 依次返回（用完重复最后一个）。"""

    def __init__(self, near_points, full_points):
        self.near_points, self.full_points, self.calls = list(near_points), list(full_points), []

    def find(self, frame, near=None, radius=48):
        from src.capture.cursor import CursorHit
        self.calls.append(near)
        seq = self.near_points if near is not None else self.full_points
        point = seq.pop(0) if len(seq) > 1 else (seq[0] if seq else None)
        return None if point is None else CursorHit(point[0], point[1], 10.0, "glove")


def test_cursor_far_away_is_found_by_full_frame_search_and_corrected():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(1544, 688))
    # 记的位置附近没有 → 整屏在 (654, 396) 找到；再取一帧确认时在它附近又找到
    finder = _SeqFinder([None, (654, 396)], [(654, 396)])
    check = CursorCheck(b, _Frames(), finder, sleep=lambda s: None)
    rec = check.check("平时")
    assert rec["where"] == "full" and rec["stable"] and rec["corrected"]
    assert b.cursor() == (654, 396) and finder.calls[:2] == [(1544, 688), None]


def test_cursor_seen_mid_motion_is_not_used_to_correct():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(663, 398))
    # 画面延迟：第一帧拍到移动途中（偏 37.8），后面几帧还在动 → 不采用
    finder = _SeqFinder([(633, 375), (645, 384), (652, 390), (657, 393)], [None])
    check = CursorCheck(b, _Frames(), finder, sleep=lambda s: None)
    rec = check.check("平时")
    assert rec["stable"] is False and not rec["corrected"] and b.cursor() == (663, 398)
    assert check.unstable == 1 and check.misses == 0
    assert check.suspect          # 下一次挪鼠标前先再核对


def test_cursor_settling_after_motion_is_used():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(700, 400))
    finder = _SeqFinder([(680, 390), (690, 395), (691, 395)], [None])
    check = CursorCheck(b, _Frames(), finder, sleep=lambda s: None)
    rec = check.check("平时")
    assert rec["corrected"] and b.cursor() == (691, 395) and rec["seen"] == [691, 395]


def test_lie_start_crosshair_check_only_fixes_gross_errors():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(700, 400))
    check = CursorCheck(b, _Frames(), _SeqFinder([(670, 370)], [None]), sleep=lambda s: None)
    rec = check.check("测谎开局", min_fix_px=80)                   # 准星偏 42px：各局画法不同，只记录
    assert rec["drift"] == 42.4 and not rec["corrected"] and b.cursor() == (700, 400)
    check.finder = _SeqFinder([None, (300, 600)], [(300, 600)])
    rec = check.check("测谎开局", min_fix_px=80)                   # 偏 447px：明显丢了位置，纠正
    assert rec["corrected"] and b.cursor() == (300, 600)


def test_misses_count_until_found_again():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(700, 400))
    check = CursorCheck(b, _Frames(), _SeqFinder([None], [None]), sleep=lambda s: None)
    check.check("平时")
    assert check.misses == 1 and not check.lost
    check.check("平时")
    assert check.lost
    check.finder = _SeqFinder([(700, 401)], [None])
    check.check("平时")
    assert check.misses == 0 and not check.lost


class _RelMouse(_ResyncMouse):
    """双机相对鼠标：归位时只记相对位移；真实光标在 real，贴屏幕边。"""

    def __init__(self, cursor, real, screen=(1920, 1080)):
        super().__init__(cursor)
        self.real, self.screen, self.nudges, self.homing = list(real), screen, [], False

    def screen_px(self):
        return self.screen

    def begin_home(self):
        self.homing = True
        return True

    def nudge(self, dx, dy):
        self.nudges.append((dx, dy))
        self.real[0] = min(self.screen[0] - 1, max(0, self.real[0] + dx))
        self.real[1] = min(self.screen[1] - 1, max(0, self.real[1] + dy))

    def end_home(self, point):
        self.homing = False
        self._cursor = point


def _idle_with(b, check, allowed=lambda: True, cfg=None):
    clock = {"t": 0.0}
    idle = IdleMouse(b, lambda: 7, allowed, lambda: False, lambda: False, lambda: None, cfg or {},
                     rng=random.Random(5), clock=lambda: clock["t"], check=check)
    idle.mover.sleep = lambda s: clock.__setitem__("t", clock["t"] + s)
    idle.mover.clock = lambda: clock["t"]
    return idle, clock


def test_home_pushes_cursor_into_top_left_corner_at_human_speed():
    from src.anticheat.cursor_check import CursorCheck
    for real in ([1900, 1070], [5, 1000], [960, 3]):
        b = _RelMouse(cursor=(1544, 688), real=real)
        check = CursorCheck(b, _Frames(), _SeqFinder([None], [None]), sleep=lambda s: None)
        idle, clock = _idle_with(b, check)
        clock["t"] = 1000.0
        assert idle.home("测试")
        assert b.real == [0, 0] and b.cursor() == (0, 0) and not b.homing
        assert all(dx <= 0 and dy <= 0 for dx, dy in b.nudges)
        assert sum(d[0] for d in b.nudges) <= -(1920 + 200) and sum(d[1] for d in b.nudges) <= -(1080 + 200)
        assert 0.4 < clock["t"] - 1000.0 < 2.0 and len(b.nudges) > 20       # 按人的速度，不是一下甩过去
        assert max(abs(dx) for dx, _ in b.nudges) < 200
        assert not idle.home("再来")                                        # 冷却中不重复归位
        assert idle.home("测谎预告", force=True)


def test_wander_homes_after_repeated_misses_then_moves_back_smoothly():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(1544, 688), real=[654, 396])
    check = CursorCheck(b, _Frames(), _SeqFinder([None], [None]), sleep=lambda s: None)
    check.misses = 2
    idle, clock = _idle_with(b, check)
    clock["t"] = 1000.0
    assert idle.wander_once()
    assert idle.homes == 1 and b.real == [0, 0]
    assert len(b.moves) > 5 and math.hypot(*b.moves[0]) < 60                # 从角上平滑移回画面


def test_resume_after_pause_marks_suspect_and_checks_before_moving():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(1544, 688), real=[654, 396])
    finder = _SeqFinder([None, (654, 396)], [(654, 396)])
    check = CursorCheck(b, _Frames(), finder, sleep=lambda s: None)
    state = {"ok": False}
    idle, clock = _idle_with(b, check, allowed=lambda: state["ok"])
    assert not idle._note_resume()
    clock["t"] += 30.0
    state["ok"] = True
    assert idle._note_resume() and check.suspect
    idle.wander_once()
    assert not check.suspect and idle.homes == 0
    assert math.hypot(b.moves[0][0] - 654, b.moves[0][1] - 396) < 30         # 从实际位置出发


def test_short_blip_does_not_mark_suspect():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(700, 400), real=[700, 400])
    check = CursorCheck(b, _Frames(), _SeqFinder([(700, 400)], [None]), sleep=lambda s: None)
    state = {"ok": False}
    idle, clock = _idle_with(b, check, allowed=lambda: state["ok"])
    idle._note_resume()
    clock["t"] += 0.5
    state["ok"] = True
    assert not idle._note_resume() and not check.suspect


def test_stage_homes_first_when_cursor_is_nowhere():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(1544, 688), real=[30, 900])
    check = CursorCheck(b, _Frames(), _SeqFinder([None], [None]), sleep=lambda s: None)
    idle, clock = _idle_with(b, check, cfg={"stage": {"delay_s": [0, 0]}})
    clock["t"] = 50.0
    idle._last_home = 0.0                                                     # 刚归过位也要归（测谎要紧）
    assert idle.stage()
    assert idle.homes == 1 and b.real == [0, 0] and len(b.moves) > 5


def test_stage_with_cursor_where_expected_does_not_home():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(700, 400), real=[700, 400])
    check = CursorCheck(b, _Frames(), _SeqFinder([(700, 400)], [None]), sleep=lambda s: None)
    idle, _ = _idle_with(b, check, cfg={"stage": {"delay_s": [0, 0]}})
    assert idle.stage() and idle.homes == 0 and b.nudges == []


def test_check_async_returns_immediately():
    from src.anticheat.cursor_check import CursorCheck
    b = _ResyncMouse(cursor=(700, 400))

    class Slow(_Finder):
        def find(self, frame, near=None, radius=48):
            time.sleep(0.2)
            return None
    check = CursorCheck(b, _Frames(), Slow(None), sleep=lambda s: None)
    t0 = time.perf_counter()
    check.check_async("测谎开局")
    check.check_async("测谎开局")                                              # 上一次还没完：不重复开
    assert time.perf_counter() - t0 < 0.05
    time.sleep(0.8)
    assert check.checks == 1


def test_esp32_mouse_ignores_moves_while_homing():
    from src.input.esp32_mouse import Esp32Mouse

    class Dev:
        relative = True

        def __init__(self):
            self.rel = []

        def move_rel(self, dx, dy):
            self.rel.append((dx, dy))
    dev = Dev()
    m = Esp32Mouse(dev, screen_size=(1920, 1080), client_origin=lambda: (277, 167))
    m.last_sent = (900, 500)
    assert m.begin_home()
    m.move(1000, 500)
    m.nudge(-30, -20)
    m.end_home((0, 0))
    assert dev.rel == [(-30, -20)] and m.cursor() == (0, 0)
    m.move(100, 50)
    assert dev.rel[-1] == (100, 50)
    single = Esp32Mouse(Dev(), screen_size=(1920, 1080))
    assert not single.begin_home()                                            # 单机读得到光标，不归位


def test_wander_blocked_or_cancelled_when_right_hand_uses_movement_keys():
    b = _Mouse(cursor=(700, 400))
    kb_busy = {"v": True}
    kb_active = {"v": False}
    idle = IdleMouse(b, lambda: 7, lambda: True, lambda: False, lambda: False, lambda: None,
                     rng=random.Random(5), keyboard_busy=lambda: kb_busy["v"],
                     keyboard_active=lambda: kb_active["v"])
    idle.mover.sleep = lambda s: None
    assert not idle.wander_once() and b.moves == []                           # 方向键刚松开静默期内不启动
    kb_busy["v"] = False
    # 中途按下方向键：立刻中断挪动，绝不同时「右手按方向 + 挪鼠标」
    orig_move = b.move

    def move_then_press(sx, sy):
        orig_move(sx, sy)
        if len(b.moves) >= 3:
            kb_active["v"] = True

    b.move = move_then_press
    assert not idle.wander_once()
    assert 3 <= len(b.moves) <= 4


def test_pick_includes_natural_micro_adjustments_within_region():
    idle, _ = _idle(cursor=(700, 400), seed=9)
    dists = [math.hypot(p[0] - 600, p[1] - 350) for _ in range(80) for p in [idle.pick((600.0, 350.0))]]
    assert any(d < 120 for d in dists) and any(d > 200 for d in dists)


def test_pick_never_clusters_on_region_boundaries():
    idle, _ = _idle(cursor=(700, 400), seed=21)
    x1, y1, x2, y2 = idle.region
    pts = [idle.pick((700.0, 400.0)) for _ in range(500)]
    assert all(x1 < x < x2 and y1 < y < y2 for x, y in pts)


def test_wander_aborts_home_when_keyboard_becomes_active():
    from src.anticheat.cursor_check import CursorCheck
    b = _RelMouse(cursor=(1544, 688), real=[654, 396])
    check = CursorCheck(b, _Frames(), _SeqFinder([None], [None]), sleep=lambda s: None)
    check.misses = 2
    kb_active = {"v": False}
    clock = {"t": 1000.0}
    idle = IdleMouse(b, lambda: 7, lambda: True, lambda: False, lambda: False, lambda: None,
                     {}, rng=random.Random(5), clock=lambda: clock["t"], check=check,
                     keyboard_busy=lambda: False, keyboard_active=lambda: kb_active["v"])
    idle.mover.sleep = lambda s: clock.__setitem__("t", clock["t"] + s)
    idle.mover.clock = lambda: clock["t"]
    orig_nudge = b.nudge

    def nudge_then_press(dx, dy):
        orig_nudge(dx, dy)
        if len(b.nudges) >= 5:
            kb_active["v"] = True

    b.nudge = nudge_then_press
    assert not idle.wander_once()
    assert 5 <= len(b.nudges) <= 6 and b.cursor() is None and not b.homing


def test_human_mover_overshoot_dwell_curve_and_streaming_flag():
    class Dev:
        streaming_idle_mouse = False

    class StreamMouse(_Mouse):
        def __init__(self):
            super().__init__(cursor=(100, 100))
            self.device = Dev()
            self.flags = []

        def move(self, sx, sy):
            self.flags.append(self.device.streaming_idle_mouse)
            super().move(sx, sy)

    b = StreamMouse()
    m, _ = _mover(b, seed=2)
    # Find an overshoot path
    found_over = False
    for s in range(40):
        m.rng = random.Random(s)
        path = m.path((100, 100), (700, 100), overshoot=True)
        xs = [p[1] for p in path]
        if max(xs) > 705.0:
            found_over = True
            peak_idx = max(range(len(path)), key=lambda i: path[i][1])
            pull_ys = [abs(p[2] - 100.0) for p in path[peak_idx:]]
            assert max(pull_ys) > 0.1
            break
    assert found_over
    assert m.move((100, 100), (700, 100), lambda: False)
    assert b.flags and all(b.flags) and not b.device.streaming_idle_mouse
