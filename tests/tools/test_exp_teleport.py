from src.bridge.actions import Limits, validate
from scripts.experiments.exp_teleport import analyze, teleport_steps


def samples(points, t0=10.0, dt=1 / 30, platform=80):
    return [[t0 + i * dt, x, y, x, y, platform, None] for i, (x, y) in enumerate(points)]


def test_steps_press_direction_before_teleport_and_pass_bridge_validation():
    steps = teleport_steps("right", 20, gaps=(200,), hold_after_ms=60)
    assert steps[0] == {"down": "right"} and steps[1] == {"wait": 20}
    assert [s.get("tap") for s in steps].count("teleport") == 2 and steps[-1] == {"up": "right"}
    keys = {"left", "right", "up", "down", "jump", "attack", "teleport"}
    validate(steps, keys, Limits(10000, 200, 5000))
    assert teleport_steps("left", 0)[1] == {"tap": "teleport", "ms": 60}


def test_analyze_separates_pre_walk_teleport_and_post_drift():
    # 原地 → 按方向键后走了 6px → 瞬移 +150 → 松键后又滑 4px
    pts = [(400, 143)] * 5 + [(402, 143), (406, 143)] + [(556, 143), (558, 143), (560, 143)]
    rec = {"direction": "right", "samples": samples(pts),
           "key_events": [{"t": 10 + 4.5 / 30, "key": "right", "down": True},
                          {"t": 10 + 6.2 / 30, "key": "teleport", "down": True},
                          {"t": 10 + 9.5 / 30, "key": "right", "down": False}]}
    r = analyze(rec)
    assert r["jumps"] == 1 and r["direction_ok"]
    assert r["pre_walk"] == 6 and r["jump_dx"] == 150 and r["post_drift"] == 4
    assert 0 < r["latency_ms"] < 40 and r["lead_ms"] == round(1.7 / 30 * 1000, 1)


def test_analyze_left_and_vertical_and_no_teleport():
    left = analyze({"direction": "left", "samples": samples([(900, 143)] * 4 + [(897, 143), (747, 143)]),
                    "key_events": [{"t": 10 + 3.5 / 30, "key": "left", "down": True},
                                   {"t": 10 + 4.2 / 30, "key": "teleport", "down": True}]})
    assert left["pre_walk"] == 3 and left["jump_dx"] == -150 and left["direction_ok"]
    up = analyze({"direction": "up", "samples": samples([(130, 143)] * 4 + [(130, -85)]),
                  "key_events": [{"t": 10 + 3.5 / 30, "key": "up", "down": True},
                                 {"t": 10 + 3.6 / 30, "key": "teleport", "down": True}]})
    assert up["jump_dy"] == -228 and up["direction_ok"]
    none = analyze({"direction": "right", "samples": samples([(400, 143)] * 4 + [(404, 143), (410, 143)]),
                    "key_events": [{"t": 10 + 3.5 / 30, "key": "right", "down": True},
                                   {"t": 10 + 3.6 / 30, "key": "teleport", "down": True}]})
    assert none["jumps"] == 0 and "jump_dx" not in none
    assert none["end_dx"] == 10 and none["end_dy"] == 0


def test_analyze_step_up_wall_reports_climb_or_block():
    # 朝向上 60px 的墙瞬移：爬上台阶 → 一次跳变 dx>0、dy=-60；被墙挡住 → 没跳变，终点只挪到墙根
    climb = analyze({"direction": "right", "samples": samples([(1370, 23)] * 4 + [(1372, 23), (1522, -37)]),
                     "key_events": [{"t": 10 + 3.5 / 30, "key": "right", "down": True},
                                    {"t": 10 + 3.8 / 30, "key": "teleport", "down": True}]})
    assert climb["jumps"] == 1 and climb["jump_dy"] == -60 and climb["end_dy"] == -60
    blocked = analyze({"direction": "right", "samples": samples([(1370, 23)] * 4 + [(1385, 23), (1398, 23)]),
                       "key_events": [{"t": 10 + 3.5 / 30, "key": "right", "down": True},
                                      {"t": 10 + 3.8 / 30, "key": "teleport", "down": True}]})
    assert blocked["jumps"] == 0 and blocked["end_dx"] == 28 and blocked["end_dy"] == 0
