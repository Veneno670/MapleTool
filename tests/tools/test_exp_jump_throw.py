from src.bridge.actions import Limits, validate
from scripts.experiments.exp_jump_throw import (analyze, ground_events, jump_throw_events, timeline_steps)

KEYS = {"left", "right", "up", "down", "jump", "attack", "teleport"}
LIMITS = Limits(10000, 200, 5000)


def test_steps_jump_before_attack_with_overlap_and_pass_bridge_validation():
    steps = timeline_steps(jump_throw_events("right", 300, 16))
    # 跳跃键按下 40ms，第 16ms 就按攻击：两个键重叠，顺序仍是先跳后攻
    assert steps[:6] == [{"down": "right"}, {"wait": 300}, {"down": "jump"}, {"wait": 16},
                         {"down": "attack"}, {"wait": 24}]
    assert steps[6] == {"up": "jump"} and steps[-1] == {"up": "right"}
    validate(steps, KEYS, LIMITS)
    same_time = timeline_steps(jump_throw_events("left", 0, 0))
    assert same_time[:3] == [{"down": "left"}, {"down": "jump"}, {"down": "attack"}]
    chain = timeline_steps(jump_throw_events("right", 300, 33, hops=3, period_ms=700))
    assert [s.get("down") for s in chain].count("jump") == 3
    validate(chain, KEYS, LIMITS)
    plain = timeline_steps(jump_throw_events("right", 300, 0, attack=False))
    assert not any(s.get("down") == "attack" for s in plain)
    validate(timeline_steps(ground_events("left", 600)), KEYS, LIMITS)


def frames(points, t0=10.0, dt=1 / 30, mobs=lambda i: []):
    return [{"t": t0+i*dt, "raw": [x, y], "x": x, "y": y, "pf": 18, "fw": [x, y], "fs": [x, y], "mobs": mobs(i)}
            for i, (x, y) in enumerate(points)]


def jump_path(x0=0., speed=175., frames_walk=12, air=20, height=110., dt=1 / 30):
    pts, x = [], x0
    for _ in range(frames_walk):
        pts.append((x, 500.)); x += speed*dt
    for k in range(1, air+1):
        s = k/air
        pts.append((x, 500.-height*4*s*(1-s))); x += speed*dt
    for _ in range(8):
        pts.append((x, 500.)); x += speed*dt
    return pts


def test_analyze_one_jump_throw_with_a_kill():
    pts = jump_path()
    t_jump = 10+11.5/30
    mob = lambda i: [[7, 300., 500., "die1" if i >= 25 else "move", False, True]]
    rec = {"direction": "right", "samples": frames(pts, mobs=mob),
           "key_events": [{"t": 10.0, "key": "right", "down": True},
                          {"t": t_jump, "key": "jump", "down": True},
                          {"t": t_jump+.033, "key": "attack", "down": True}]}
    r = analyze(rec)
    hop = r["hops"][0]
    assert r["source"] == "pose" and abs(r["walk_speed"]-175) < 2
    assert hop["jumped"] and 0 < hop["takeoff_ms"] < 60 and abs(hop["height"]-110) < 3
    assert 600 < hop["air_ms"] < 700 and abs(hop["air_speed"]-175) < 10
    assert hop["attack_delay_ms"] == 33.0
    assert hop["kills"][0]["track_id"] == 7 and hop["kills"][0]["ahead"] > 150
    assert hop["nearest"]["track_id"] == 7 and hop["hit_nearest"] is True


def test_analyze_flags_a_throw_that_skips_the_nearest_mob():
    pts = jump_path()
    t_jump = 10+11.5/30
    mobs = lambda i: [[7, 200., 500., "move", False, True], [8, 400., 500., "die1" if i >= 25 else "move", False, True]]
    r = analyze({"direction": "right", "samples": frames(pts, mobs=mobs),
                 "key_events": [{"t": 10.0, "key": "right", "down": True},
                                {"t": t_jump, "key": "jump", "down": True},
                                {"t": t_jump+.2, "key": "attack", "down": True}]})
    hop = r["hops"][0]
    assert hop["nearest"]["track_id"] == 7 and hop["kills"][0]["track_id"] == 8 and hop["hit_nearest"] is False


def test_analyze_eaten_jump_and_ground_stall():
    flat = [(i*175/30, 500.) for i in range(12)]+[(12*175/30, 500.)]*21+[((12+k)*175/30, 500.) for k in range(10)]
    ground = analyze({"direction": "right", "samples": frames(flat),
                      "key_events": [{"t": 10.0, "key": "right", "down": True},
                                     {"t": 10+11.5/30, "key": "attack", "down": True}]})
    assert ground["ground_stall_ms"] > 600 and not ground["kills"]
    eaten = analyze({"direction": "right", "samples": frames(flat),
                     "key_events": [{"t": 10.0, "key": "right", "down": True},
                                    {"t": 10+11.5/30, "key": "jump", "down": True},
                                    {"t": 10+11.5/30, "key": "attack", "down": True}]})
    assert eaten["hops"][0]["jumped"] is False and eaten["hops"][0]["kills"] == []


def arcs_path(n, arcs, speed=175., height=110., dt=1 / 30):
    """匀速前进，arcs 里每段 (起始帧, 帧数) 是一次抛物线跳跃。"""
    pts = []
    for i in range(n):
        y = 500.
        for first, length in arcs:
            if first < i <= first+length:
                k = (i-first)/length
                y = 500.-height*4*k*(1-k)
        pts.append((i*speed*dt, y))
    return pts


def test_analyze_chain_rejump_after_landing():
    pts = arcs_path(60, [(12, 20), (36, 20)])          # 第 32 帧落地，第 36 帧再起跳
    r = analyze({"direction": "right", "samples": frames(pts),
                 "key_events": [{"t": 10.0, "key": "right", "down": True},
                                {"t": 10+11.5/30, "key": "jump", "down": True},
                                {"t": 10+35.5/30, "key": "jump", "down": True}]})
    assert [h["jumped"] for h in r["hops"]] == [True, True]
    assert 80 < r["hops"][1]["rejump_after_land_ms"] < 200 and abs(r["cycle_speed"]-175) < 10
