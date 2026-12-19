import json
import logging
import math
import random
from types import SimpleNamespace

import numpy as np
import pytest

from src.anticheat.clean_follow import CleanFollowFilter
from src.anticheat.mouse import MouseFollower


def _run(f, points, hz=50.0, t0=0.0, cursor=None):
    out = []
    for i, p in enumerate(points):
        out.append(f.step(p, t0 + i / hz, cursor))
    return np.array(out)


def test_constant_velocity_has_no_steady_lag():
    # 原版连续弹簧（human_habit=False）匀速无稳态滞后；默认真人习惯模式保持在安全包络内脉冲跟随
    f_spring = CleanFollowFilter(rng=random.Random(1), human_habit=False)
    pts = [(100 + 120 * i / 50, 300) for i in range(150)]
    out_spring = _run(f_spring, pts)
    assert np.hypot(*(out_spring - np.array(pts)).T)[100:].max() < 1.5

    f_habit = CleanFollowFilter(rng=random.Random(1))
    out_habit = _run(f_habit, pts)
    err_habit = np.hypot(*(out_habit - np.array(pts)).T)[100:]
    assert np.median(err_habit) < 15.0 and err_habit.max() < 24.0


def test_frame_rate_independent():
    for hz in (30.0, 60.0):
        f_spring = CleanFollowFilter(rng=random.Random(1), human_habit=False)
        n = int(3 * hz)
        pts = [(100 + 150 * i / hz, 200 + 60 * i / hz) for i in range(n)]
        out_spring = _run(f_spring, pts, hz)
        assert np.hypot(*(out_spring[-int(hz):] - np.array(pts[-int(hz):])).T).max() < 1.5

        f_habit = CleanFollowFilter(rng=random.Random(1))
        out_habit = _run(f_habit, pts, hz)
        assert np.hypot(*(out_habit[-int(hz):] - np.array(pts[-int(hz):])).T).max() < 26.0


def test_noise_is_smoothed_without_back_and_forth():
    rng = np.random.default_rng(0)
    f = CleanFollowFilter(rng=random.Random(1), still_px=0)   # 只测平滑本身（倒计时冻结另有测试）
    pts = [(400 + rng.normal(0, 4), 300 + rng.normal(0, 4)) for _ in range(300)]
    out = _run(f, pts)[50:]
    assert np.std(out[:, 0]) < 1.5 and np.std(out[:, 1]) < 1.5
    steps = np.hypot(*np.diff(out, axis=0).T)
    assert steps.max() < 1.0                     # 原始坐标每帧来回跳 5px 以上，输出每帧不到 1px


def test_rotating_shape_in_countdown_keeps_cursor_absolutely_still():
    """11-29：倒计时时图形原地旋转，识别框中心晃 1~2px；光标停稳后一个像素都不动。"""
    rng = np.random.default_rng(1)
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(683 + rng.normal(0, 1.5), 370 + rng.normal(0, 1.5)) for _ in range(250)]
    out = np.round(_run(f, pts, hz=52))[30:]
    assert len({tuple(p) for p in out}) == 1
    assert f.holding


def test_freeze_only_in_countdown_not_after_minigame_starts():
    """静止保持只用于倒计时：图形动过之后，中途再停下来也不冻结；新一局 begin_round() 重新启用。"""
    rng = np.random.default_rng(2)
    f = CleanFollowFilter(rng=random.Random(1))
    jitter = lambda x, y: (x + rng.normal(0, 1.5), y + rng.normal(0, 1.5))
    pts = ([jitter(300, 300) for _ in range(100)]                       # 倒计时：原地旋转
           + [(300 + 100 * i / 50, 300) for i in range(1, 51)]          # 小游戏开始：移动 1 秒
           + [jitter(400, 300) for _ in range(150)])                    # 中途停住 3 秒
    out = np.round(_run(f, pts))
    assert len({tuple(p) for p in out[30:100]}) == 1                     # 倒计时一动不动
    assert f.shape_moved and not f.holding
    assert len({tuple(p) for p in out[200:]}) > 1                        # 小游戏中停住时不冻结
    f.begin_round()
    assert not f.shape_moved


def test_entry_glide_reaches_shape_before_any_freeze():
    """倒计时开始时光标从别处挪到图形上：冻结不参与滑行，到达时间与关掉冻结时相同，到了之后才冻住。"""
    rng = np.random.default_rng(3)
    pts = [(683 + rng.normal(0, 1.5), 370 + rng.normal(0, 1.5)) for _ in range(150)]
    arrive = {}
    for name, kw in (("on", {}), ("off", {"still_px": 0})):
        f = CleanFollowFilter(rng=random.Random(1), **kw)
        cur, out = (380, 600), []
        for i, p in enumerate(pts):
            q = f.step(p, i / 52, cur)
            cur = (int(round(q[0])), int(round(q[1])))
            out.append(cur)
        d = np.hypot(*(np.array(out, float) - [683, 370]).T)
        arrive[name] = int(np.argmax(d < 5))
        if name == "on":
            assert d[arrive[name]:].max() < 6 and f.holding
            assert len(set(out[arrive[name] + 10:])) == 1
    assert arrive["on"] == arrive["off"] and arrive["on"] > 5      # 确实从远处滑过来，且没被耽误


def test_small_drift_in_countdown_follows_then_refreezes():
    rng = np.random.default_rng(4)
    j = lambda x: (x + rng.normal(0, 1.0), 300 + rng.normal(0, 1.0))
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [j(300) for _ in range(100)] + [j(308) for _ in range(150)]  # 倒计时中坐标挪了 8px
    out = np.round(_run(f, pts))
    assert abs(out[-1, 0] - 308) <= 3 and len({tuple(p) for p in out[-60:]}) == 1   # 跟过去并重新冻住
    assert not f.shape_moved                     # 小幅挪动不算小游戏开始


def test_slow_start_still_ends_countdown_freeze():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(300.0, 300.0)] * 100 + [(300.0 + 20 * i / 50, 300.0) for i in range(1, 151)]  # 20px/s 慢速起步
    out = _run(f, pts)
    assert f.shape_moved and not f.holding       # 离开倒计时位置 >15px：本局不再冻结
    assert abs(out[-1, 0] - pts[-1][0]) < 6


def test_freeze_time_window_ends_freezing_even_if_shape_never_moves():
    rng = np.random.default_rng(5)
    f = CleanFollowFilter(rng=random.Random(1), still_window_s=5.0)
    f.begin_round(0.0)
    pts = [(500 + rng.normal(0, 1.5), 400 + rng.normal(0, 1.5)) for _ in range(400)]   # 8 秒都原地
    out = np.round(_run(f, pts))
    assert len({tuple(p) for p in out[30:240]}) == 1     # 5 秒内冻住
    assert f.shape_moved and not f.holding               # 超过 5 秒：本局不再冻结
    assert len({tuple(p) for p in out[260:]}) > 1


def test_freeze_never_locks_cursor_away_from_target():
    """随机压力测试：随机游走、随机停顿、随机跳变、随机把握程度。冻住时光标离清洗后目标不超过放开距离，
    冻结不超过时间上限，结束时光标总能回到目标附近（不会互相锁死）。"""
    for seed in range(40):
        rng = np.random.default_rng(seed)
        f = CleanFollowFilter(rng=random.Random(seed))
        f.begin_round(0.0)
        x, y, vx, vy = 500.0, 400.0, 0.0, 0.0
        cur = (300, 300)
        for i in range(52 * 12):
            t = i / 52
            r = rng.random()
            if r < 0.01:
                vx, vy = rng.normal(0, 150, 2)           # 换方向/起步
            elif r < 0.02:
                vx, vy = 0.0, 0.0                         # 停住
            elif r < 0.025:
                x, y = x + rng.normal(0, 80), y + rng.normal(0, 80)   # 跳变（重新锁定）
            x, y = x + vx / 52, y + vy / 52
            unc = (float(abs(rng.normal(0, 15))), float(rng.uniform(0.2, 1.0)))
            p = f.step((x + rng.normal(0, 1.5), y + rng.normal(0, 1.5)), t, cur, unc)
            cur = (int(round(p[0])), int(round(p[1])))
            if f.holding:
                assert t < f.still_window_s + 1e-9
                assert math.dist(f.out, f.p) <= f.still_release_px + 1e-6
        # 最后 2 秒停住：光标一定能回到目标附近
        for j in range(104):
            p = f.step((x, y), 12 + j / 52, cur, (2.0, 0.9))
            cur = (int(round(p[0])), int(round(p[1])))
        assert math.dist(cur, (x, y)) < 6, seed


def test_still_hold_releases_as_soon_as_shape_moves():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(300.0, 300.0)] * 100 + [(300.0 + 100 * i / 50, 300.0) for i in range(1, 101)]
    out = _run(f, pts)
    assert f.holding is False
    assert out[110, 0] > 301                     # 开始移动后 0.2 秒内已经跟上来
    lag = np.hypot(*(out[150:] - np.array(pts[150:])).T)
    assert lag.max() < 22.0                      # 1 秒后稳定在安全包络内（含自然微停与脉冲）


def test_single_spike_is_dropped():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(100 + 100 * i / 50, 300) for i in range(150)]
    pts[80] = (pts[80][0] + 90, 300 + 40)       # 一帧跳开 98px 再回来
    out = _run(f, pts)
    err = np.hypot(*(out - np.array(pts)).T)
    err[80] = 0
    assert err[30:].max() < 22.0                # 远小于 98px 尖峰，尖峰完全被清洗层丢弃
    assert f.summary() == {"jumps": 0, "dropped": 1, "held": 0}


def test_sustained_jump_glides_over_without_overshoot():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(300, 300)] * 50 + [(420, 300)] * 100
    out = _run(f, pts)
    assert out[:, 0].max() <= 420.5              # 不冲过头（纯卡尔曼会冲到约 457）
    assert abs(out[-1, 0] - 420) < 1.0
    assert np.all(np.diff(out[50:, 0]) >= -0.01)  # 只往前走，不来回
    assert f.summary()["jumps"] == 1


def _run_u(f, points, unc, hz=50.0):
    return np.array([f.step(p, i / hz, None, u) for i, (p, u) in enumerate(zip(points, unc))])


SURE, UNSURE = (3.0, 0.9), (40.0, 0.3)


def test_unsure_misidentification_is_not_followed():
    """跟踪器拿不准时跳到 120px 外的别的图形上 0.4 秒又跟回来：光标沿原路径走，不跟过去。"""
    f = CleanFollowFilter(rng=random.Random(1))
    path = [(100 + 80 * i / 50, 300) for i in range(150)]
    pts, unc = list(path), [SURE] * 150
    for i in range(60, 80):                      # 1.2~1.6 秒认错
        pts[i] = (path[i][0] + 70, 300 - 100)
        unc[i] = UNSURE
    out = _run_u(f, pts, unc)
    dev = np.hypot(*(out - np.array(path)).T)
    assert dev[55:].max() < 22                   # 不改时会滑到约 120px 外
    s = f.summary()
    assert s["jumps"] == 0 and s["held"] > 0
    # 对照：不传把握程度就是原来的行为，会跟过去
    g = CleanFollowFilter(rng=random.Random(1))
    old = np.array([g.step(p, i / 50) for i, p in enumerate(pts)])
    assert np.hypot(*(old - np.array(path)).T)[55:100].max() > 60


def test_real_relocation_is_followed_once_sure_again():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(300, 300)] * 50 + [(420, 300)] * 100
    unc = [SURE] * 50 + [UNSURE] * 10 + [SURE] * 90   # 换位置后先拿不准 0.2 秒，之后有把握
    out = _run_u(f, pts, unc)
    assert abs(out[-1, 0] - 420) < 1.0 and out[:, 0].max() <= 420.5
    assert np.all(np.diff(out[50:, 0]) >= -0.01)
    assert out[65, 0] < 330                      # 拿不准期间还没过去
    assert f.summary()["jumps"] == 1


def test_unsure_gate_off_ignores_uncertainty():
    f = CleanFollowFilter(rng=random.Random(1), unsure_gate=False)
    path = [(100 + 80 * i / 50, 300) for i in range(150)]
    pts, unc = list(path), [SURE] * 150
    for i in range(60, 80):
        pts[i] = (path[i][0] + 70, 300 - 100)
        unc[i] = UNSURE
    out = _run_u(f, pts, unc)
    assert np.hypot(*(out - np.array(path)).T)[55:100].max() > 60   # 关掉后同原来：跟过去
    assert f.summary()["held"] == 0


def test_tracker_uncertainty_is_read_only_spread_and_confidence():
    from src.anticheat.tracker.motion_decoder import MotionDecoder
    from src.anticheat.tracker.yolo_motion_tracker import YoloMotionTracker
    tr = YoloMotionTracker.__new__(YoloMotionTracker)     # 不加载模型，只测这个只读接口
    tr.decoder, tr.confidence = None, 0.8
    assert tr.uncertainty() is None
    tr.decoder = MotionDecoder(50.0, 450.0)
    tr.decoder.seed((100.0, 100.0))
    assert tr.uncertainty() == (0.0, 0.8)
    tr.decoder.beam.append(dict(p=np.array([140.0, 100.0]), v=np.zeros(2), score=0.0, unseen=0.0, j=None))
    spread, conf = tr.uncertainty()                          # 两条同分候选：加权输出在中间，离最优 20px
    assert abs(spread - 20.0) < 1e-6 and conf == 0.8
    assert len(tr.decoder.beam) == 2                         # 只读：不改解码器状态


def test_mouse_follower_passes_uncertainty_and_records_it(tmp_path, monkeypatch, caplog):
    f, state, moves = _follower(tmp_path, monkeypatch, CleanFollowFilter(rng=random.Random(1)))
    f.begin()
    for i in range(120):
        state["time"] = i / 50
        x = 300 + i
        if 60 <= i < 75:
            f.follow(x + 70, 100, UNSURE)                    # 拿不准时跳到别处
        else:
            f.follow(x, 200, SURE)
    with caplog.at_level(logging.WARNING):
        f.end()
    assert "拿不准先不认" in caplog.text and "认定跳变 0 次" in caplog.text
    rows = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[1:]]
    assert rows[0]["spread"] == 3.0 and rows[0]["conf"] == 0.9 and rows[65]["spread"] == 40.0
    ys = [r["screen"][1] for r in rows[50:]]                 # 开局滑入之后
    assert moves and max(ys) - min(ys) < 15                  # 光标没被拽去 100px 外


def test_unsure_hold_times_out():
    f = CleanFollowFilter(rng=random.Random(1))
    pts = [(300, 300)] * 50 + [(420, 300)] * 100
    out = _run_u(f, pts, [SURE] * 50 + [UNSURE] * 100)  # 一直拿不准：最多等 0.5 秒也认
    assert f.summary()["jumps"] == 1 and abs(out[-1, 0] - 420) < 1.0


def test_entry_glides_from_cursor_without_teleport(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda *a: pytest.fail("逐帧滤波不可等待"))
    f = CleanFollowFilter(rng=random.Random(1))
    first = f.step((500, 0), 0.0, cursor=(0, 0))
    assert 0 < first[0] < 100
    point = first
    for i in range(1, 90):
        point = f.step((500, 0), i / 60, cursor=(round(point[0]), round(point[1])))
    assert math.dist(point, (500, 0)) < 2


def test_gap_resets_and_cursor_correction_restarts_from_cursor():
    f = CleanFollowFilter(rng=random.Random(1))
    for i in range(30):
        p = f.step((200, 200), i / 50)
    assert math.dist(p, (200, 200)) < 1
    # 超过 250ms 没更新：新一轮，从实际光标滑入
    p = f.step((200, 200), 2.0, cursor=(0, 200))
    assert 0 <= p[0] < 60
    # 跟踪中光标被纠正到远处（画面核对/手动挪过）：从光标处滑回，不瞬移
    for i in range(1, 60):
        p = f.step((200, 200), 2.0 + i / 50, cursor=(round(p[0]), round(p[1])))
    p = f.step((200, 200), 3.2, cursor=(600, 200))
    assert p[0] > 540


def _follower(tmp_path, monkeypatch, smoother):
    import src.anticheat.mouse as module
    state = {"time": 0.0, "cursor": (0, 0)}
    moves = []

    def move(x, y):
        moves.append((x, y))
        state["cursor"] = (x, y)
    backend = SimpleNamespace(cursor=lambda: state["cursor"], key_down=lambda k: False, move=move,
                              client_to_screen=lambda h, x, y: (x + 10, y + 20))
    monkeypatch.setattr(module.time, "perf_counter", lambda: state["time"])
    f = MouseFollower(lambda: 7, lambda: True, backend=backend, trace_dir=tmp_path, smoother=smoother)
    return f, state, moves


def test_mouse_follower_drives_clean_follow_and_logs_summary(tmp_path, monkeypatch, caplog):
    f, state, moves = _follower(tmp_path, monkeypatch, CleanFollowFilter(rng=random.Random(1)))
    f.begin()
    for i in range(120):
        state["time"] = i / 50
        f.follow(300 + i, 200)
    with caplog.at_level(logging.WARNING):
        f.end()
    assert moves and math.dist(moves[-1], (300 + 119 + 10, 220)) < 16
    assert all(isinstance(v, int) for m in moves for v in m)
    assert "坐标清洗：认定跳变 0 次、丢弃尖峰点 0 个" in caplog.text
    rows = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[1:]]
    assert rows[-1]["target"] == [419, 200]


def test_config_builds_clean_follow_with_parameters():
    from src.common.config import load_config
    from src.core import ConsoleCore
    sm = ConsoleCore._lie_mouse_smoother(load_config()["anticheat"])
    assert isinstance(sm, CleanFollowFilter)
    assert sm.unsure_gate and sm.unsure_spread_px == 20 and sm.unsure_conf == 0.5 and sm.unsure_hold_s == 0.5
    assert sm.still_px == 3 and sm.still_window_s == 4.0     # 倒计时冻结上限 4 秒（11-29 用户定）
    assert sm.human_habit and sm.base_pause_scale == 1.0 and sm.base_stroke_tempo == 1.0 and sm.base_bow_scale == 1.0
    sm = ConsoleCore._lie_mouse_smoother({"mouse_smoothing": {"mode": "clean_follow", "clean_q": 300, "clean_r": 4,
                                                              "follow_w": 30, "jump_px": 0, "unsure_gate": False,
                                                              "unsure_spread_px": 30, "unsure_conf": 0.4,
                                                              "human_habit": False, "pause_scale": 1.2,
                                                              "stroke_tempo": 0.9, "bow_scale": 0.5}})
    assert sm.q == 300 and sm.r2 == 16 and sm.w == 30 and sm.jump_px == 0
    assert not sm.unsure_gate and sm.unsure_spread_px == 30 and sm.unsure_conf == 0.4
    assert not sm.human_habit and sm.base_pause_scale == 1.2 and sm.base_stroke_tempo == 0.9 and sm.base_bow_scale == 0.5


def test_human_habit_produces_pauses_pulses_and_round_variation():
    """12-03：默认真人习惯层在活跃移动段产生自然短微停、速度脉冲调制与局间差异，且稳妥留在目标安全圈内。"""
    hz = 50.0
    pts = [(680 + 180 * math.cos(0.75 * i / hz), 360 + 110 * math.sin(0.95 * i / hz)) for i in range(600)]
    f = CleanFollowFilter(rng=random.Random(7), still_px=0)
    f.begin_round(0.0)
    p1 = (f._round_pause, f._round_tempo, f._round_bow_bias)
    cur = (int(round(pts[0][0])), int(round(pts[0][1])))
    move_ts, errs = [], []
    for i, pt in enumerate(pts):
        t = i / hz
        sx, sy = f.step(pt, t, cur)
        nxt = (int(round(sx)), int(round(sy)))
        if nxt != cur:
            move_ts.append(t)
            cur = nxt
        if i >= 50:
            errs.append(math.dist(cur, pt))
    gaps_ms = np.diff(move_ts) * 1000.0
    pause_pct = 100.0 * float(np.sum(gaps_ms[gaps_ms >= 60.0])) / (12.0 * 1000.0)
    assert pause_pct >= 5.0                      # 确实出现自然短微停（旧弹簧近乎 0%）
    assert float(np.median(errs)) < 20.0 and max(errs) < 35.0
    # 下一局 begin_round 重新采样手感画像
    f.begin_round(20.0)
    p2 = (f._round_pause, f._round_tempo, f._round_bow_bias)
    assert p1 != p2


def test_countdown_white_gate_rejects_start_text_jump_but_keeps_real_white_target():
    """12-03：还原 12-01 03:04 f135——真目标刚变透明时，上方 ~117px 的白色「开始」字样不得触发 COUNTDOWN seed 跳变；
    而正常倒计时/白色移动帧和短暂闪烁后的近邻回切仍正常跟踪。"""
    from types import SimpleNamespace
    from src.anticheat.tracker.yolo_motion_tracker import YoloMotionTracker

    def make_tracker(pos=(690.0, 340.0), radius=60.0):
        tr = YoloMotionTracker.__new__(YoloMotionTracker)
        tr.target_radius = radius
        tr._source_height = 768
        tr._scale = 1.0
        tr.position = np.array(pos, np.float32)
        tr.velocity = np.zeros(2, np.float32)
        tr.decoder = None
        tr.identity_diagnostics = {}
        tr._white_finished = False
        tr._transparent_since = None
        tr._held_seconds = 0.0
        tr._frame_motion_support = []
        tr.mode = "COUNTDOWN"
        tr.confidence = 0.95
        tr._last_seen_t = 0.0

        def encode(t, rad, dets, ratios, white, wc, rc):
            pts = (dets[:, :2] + dets[:, 2:4]) * 0.5 if len(dets) else np.empty((0, 2), np.float32)
            ids = np.arange(len(dets), dtype=np.int64)
            return np.zeros((len(dets), 36), np.float32), pts.astype(np.float32), ids

        tr.motion_encoder = SimpleNamespace(
            encode=encode,
            background=SimpleNamespace(offset=np.zeros(2), orbit=SimpleNamespace(model=None, error=None)),
            decoy_ids=[],
            decoy_scores=[],
        )
        tr.identity_model = SimpleNamespace(predict=lambda feat: np.full(len(feat), 0.8, np.float32))
        return tr

    def box(cx, cy, r=55.0):
        return np.array([cx - r, cy - r, cx + r, cy + r, 0.9], np.float32)

    # 1) 正常白色目标：离当前位置 24px（实测最大微漂 28.5px 以内）→ 走 COUNTDOWN
    tr = make_tracker((690.0, 340.0))
    solid = np.zeros((500, 900), np.float32)
    solid[270:360, 645:735] = 1.0  # 白色质心在 (690, 315)，距当前 25px
    tr._associate(np.array([box(690, 316)]), None, None, solid, 0.02, 1.0)
    assert tr.mode == "COUNTDOWN" and tr.confidence == 0.95
    assert math.dist(tr.position, (690.0, 315.0)) < 2.0

    # 2) 真目标变透明（无白色），上方 117px 的「开始」字样发白 → 必须拒绝，不能 seed 到 (704, 198)
    solid2 = np.zeros((500, 900), np.float32)
    solid2[155:240, 660:748] = 1.0  # 「开始」白色区中心 (704, 197.5)，距 (690, 315) 约 118px
    dets = np.array([box(688, 318), box(704, 198)])
    tr._associate(dets, None, None, solid2, 0.02, 1.02)
    assert tr.mode != "COUNTDOWN"
    assert tr._transparent_since == 1.02
    assert math.dist(tr.position, (688.0, 318.0)) < 15.0  # 留在真目标上，没被「开始」拽走

    # 3) 已变透明后，50px 外的亮块仍被收紧的 0.65R(39px) 挡掉；12px 内的自身闪烁仍可跟踪
    solid3 = np.zeros((500, 900), np.float32)
    solid3[250:286, 668:708] = 1.0  # 仅照亮上方 50px 的框 (688, 268)，不与真目标框重叠
    tr._associate(np.array([box(688, 318, r=20), box(688, 268, r=20)]), None, None, solid3, 0.02, 1.04)
    assert tr.mode != "COUNTDOWN"
    solid4 = np.zeros((500, 900), np.float32)
    solid4[270:345, 650:725] = 1.0  # 距真目标约 12px
    tr._associate(np.array([box(688, 308)]), None, None, solid4, 0.02, 1.06)
    assert tr.mode == "COUNTDOWN"

    # 4) 连续白色移动（如 11-30 13:54）且发生 0.1s 掉帧（移动 30px）→ 仍放行
    tr2 = make_tracker((650.0, 380.0))
    solid5 = np.zeros((500, 900), np.float32)
    solid5[340:420, 580:660] = 1.0  # 质心 (620, 380)，距 650 刚好 30px
    tr2._associate(np.array([box(620, 380)]), None, None, solid5, 0.10, 5.0)
    assert tr2.mode == "COUNTDOWN" and math.dist(tr2.position, (620.0, 380.0)) < 2.0


def test_midgame_glide_finish_preserves_non_zero_velocity():
    f = CleanFollowFilter(rng=random.Random(1), still_px=0)
    f.begin_round(0.0)
    f.shape_moved = True
    f.step((300.0, 300.0), 0.016, cursor=(100.0, 300.0))
    assert f.glide is not None
    t = 0.032
    while f.glide is not None and t < 3.0:
        f.step((300.0 + 140.0 * t, 300.0), t)
        t += 0.016
    assert f.glide is None
    assert float(np.hypot(*f.ov)) > 10.0


def test_advance_preserves_kalman_semigroup_and_caps_coast():
    """高频帧间 advance() 与直接跨整帧预测的卡尔曼先验一致，且视觉超时 MAX_COAST_S 后停止外推。"""
    f_ref = CleanFollowFilter(rng=random.Random(7), human_habit=False, still_px=0)
    f_sub = CleanFollowFilter(rng=random.Random(7), human_habit=False, still_px=0)
    assert f_sub.advance(0.01) is None                    # 尚未收到观测不外推
    for i in range(40):
        t = i / 30.0
        pt = (200.0 + 180.0 * t, 300.0 + 60.0 * t)
        if i > 0:
            # 在两个 30Hz 观测之间插入 3 次 120Hz advance()
            for k in (1, 2, 3):
                res = f_sub.advance((i - 1) / 30.0 + k / 120.0)
                assert res is not None
        f_ref.step(pt, t)
        f_sub.step(pt, t)
    assert np.allclose(f_sub.p, f_ref.p, atol=1e-6)
    assert np.allclose(f_sub.v, f_ref.v, atol=1e-6)
    assert np.allclose(f_sub.P, f_ref.P, atol=1e-6)
    # 超过 MAX_COAST_S（120ms）没有新视觉帧时停止盲目外推
    last_t = 39 / 30.0
    assert f_sub.advance(last_t + 0.05) is not None
    assert f_sub.advance(last_t + f_sub.MAX_COAST_S + 0.02) is None


def test_advance_preserves_countdown_freeze_and_smooths_glide():
    """倒计时冻住期间 advance() 绝不吐像素；进场滑行期间 advance() 按高频顺滑推进。"""
    f = CleanFollowFilter(rng=random.Random(3))
    f.begin_round(0.0)
    cur = (200, 200)
    f.step((500.0, 300.0), 0.0, cursor=cur)
    assert f.glide is not None
    # 进场滑行期间，在单次 30fps 间隔里多次 advance() 都顺滑向目标推进
    glide_pts = []
    for k in range(1, 5):
        pos = f.advance(k * 0.008, cur)
        assert pos is not None
        cur = (int(round(pos[0])), int(round(pos[1])))
        glide_pts.append(cur)
    assert glide_pts[-1][0] > 200 and glide_pts[-1][0] < 500

    # 倒计时停稳冻住后，高频 advance() 一个像素都不发
    f2 = CleanFollowFilter(rng=random.Random(3))
    f2.begin_round(0.0)
    for i in range(40):
        f2.step((500.0, 300.0), i / 50.0)
    assert f2.holding
    frozen = (int(round(f2.out[0])), int(round(f2.out[1])))
    for k in range(1, 10):
        pos = f2.advance(39 / 50.0 + k * 0.008, frozen)
        assert pos is not None
        assert (int(round(pos[0])), int(round(pos[1]))) == frozen
