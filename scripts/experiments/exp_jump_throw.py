"""跳标（带方向起跳后马上放双飞斩）实测：按键时间戳 + 实验期间高频轮询的定位与怪物，逐次分析。

要回答的问题（docs：跳标讨论，11-05）：
1. 按跳以后隔多少毫秒按攻击，才是空中出手（起跳不被吃、横向速度不掉）而不是地面出手；
2. 空中出手时横向速度会不会掉、一跳飞多远多久；
3. 落地后能不能马上再跳、连续跳标每轮多少时间多少距离；
4. 对照：地面边走边打每打一下少走多少。

场地：选一块平坦的平台，起点两端留足余量（140% 移速下：单跳一次约走 230px（含先走 0.6s），两连跳约 350px，三连跳约 470px，
P18 可走跨度约 420px 只够两连跳）；delay 组想确认「真的打中」时加 --target，
等前方 120–380px 同一层有怪才起跳，怪死了就算打中。需在控制台勾选「允许控制」，角色配置 input.keys
里有 jump、attack；战斗不要在运行。

python scripts/experiments/exp_jump_throw.py baseline --platform 18 --lo -350 --hi 0 --reps 6
python scripts/experiments/exp_jump_throw.py delay --platform 18 --lo -350 --hi 0 --delays 0,16,33,50,80,120 --reps 4
python scripts/experiments/exp_jump_throw.py ground --platform 18 --lo -350 --hi 0 --reps 6
python scripts/experiments/exp_jump_throw.py chain --platform 18 --lo -350 --hi 0 --delay 33 --periods 650,700,750 --hops 2
python scripts/experiments/exp_jump_throw.py analyze            # 汇总 .runtime/exp_jump_throw.jsonl

每次结果追加到 .runtime/exp_jump_throw.jsonl（含原始轮询样本，可重新分析）。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call  # noqa: E402

OUT = ROOT / ".runtime" / "exp_jump_throw.jsonl"
JUMP_TAP_MS = 40
ATTACK_TAP_MS = 40
RISE_PX = 6           # 脚底比起跳前高出这么多才算离地（主画面 / 世界像素）
LAND_PX = 3           # 回到起跳高度这么近算落地
SETTLE_S = 0.6
KILL_WINDOW_S = 1.5


def get(path):
    code, data, _ = call("GET", path)
    if code != 200:
        raise RuntimeError(f"{path} {code} {data[:200]!r}")
    return json.loads(data)


def post(path, body, timeout=60):
    code, data, _ = call("POST", path, body, timeout=timeout)
    r = json.loads(data)
    if code != 200:
        raise RuntimeError(f"{path} {code} {r}")
    return r


def check_ready():
    status = get("/status")
    if not (status.get("window") or {}).get("foreground"):
        raise RuntimeError("游戏不在前台")
    if not status.get("allowed"):
        raise RuntimeError("控制台未勾选「允许控制」")
    keys = (status.get("input") or {}).get("keys", {})
    missing = [k for k in ("jump", "attack") if k not in keys]
    if missing:
        raise RuntimeError(f"角色配置缺少按键 {missing}")


def compact(perception):
    """一帧感知里实验要用的部分：画面时间戳、小地图定位、主画面脚底、怪。"""
    pose, me = perception.get("pose") or {}, perception.get("self") or {}
    mobs = [[m.get("track_id"), *(m.get("world") or (None, None)), m.get("action"), bool(m.get("killed_by_hp")),
             bool(m.get("fresh"))] for m in perception.get("mobs") or ()]
    return {"t": perception.get("timestamp"), "raw": pose.get("raw"), "x": pose.get("x"), "y": pose.get("feet_y"),
            "pf": pose.get("platform"), "fw": me.get("feet_world"), "fs": me.get("feet_screen"), "mobs": mobs}


class Poller(threading.Thread):
    """实验期间轮询 /perception（画面时间戳与按键事件同一 perf_counter 时钟）。"""

    def __init__(self, period=1 / 60):
        super().__init__(daemon=True, name="JumpThrowPoller")
        self.period, self.samples, self.stop_flag = period, [], threading.Event()

    def run(self):
        last = None
        while not self.stop_flag.is_set():
            try:
                p = get("/perception")
            except Exception:  # noqa: BLE001 - 轮询偶发失败不影响按键
                p = {}
            if p.get("frame_id") is not None and p.get("frame_id") != last and (p.get("pose") or {}).get("ok"):
                last = p.get("frame_id")
                self.samples.append(compact(p))
            time.sleep(self.period)


def timeline_steps(events):
    """[(毫秒, 'down'/'up', 键)] → 桥接动作步骤：按时间排序，中间插 wait；同一时刻先 down 后 up。"""
    order = sorted(events, key=lambda e: (e[0], 0 if e[1] == "down" else 1))
    steps, now = [], 0
    for t, op, key in order:
        if t > now:
            steps.append({"wait": int(round(t - now))})
            now = t
        steps.append({op: key})
    return steps


def jump_throw_events(direction, lead_ms, delay_ms, *, hops=1, period_ms=700, attack=True, tail_ms=700):
    """按住方向键 lead 后起跳；每跳在按下跳跃键 delay 毫秒后按攻击；最后一跳后再按住 tail（约等于空中时长）松方向键。"""
    events = [(0, "down", direction)]
    for hop in range(hops):
        t = lead_ms+hop*period_ms
        events += [(t, "down", "jump"), (t+JUMP_TAP_MS, "up", "jump")]
        if attack:
            events += [(t+delay_ms, "down", "attack"), (t+delay_ms+ATTACK_TAP_MS, "up", "attack")]
    end = lead_ms+(hops-1)*period_ms+max(JUMP_TAP_MS, delay_ms+ATTACK_TAP_MS)+tail_ms
    return events+[(end, "up", direction)]


def ground_events(direction, lead_ms, tail_ms=1200):
    """对照：边走边按一下攻击（现在机器人的边走边打）。"""
    return [(0, "down", direction), (lead_ms, "down", "attack"), (lead_ms+ATTACK_TAP_MS, "up", "attack"),
            (lead_ms+ATTACK_TAP_MS+tail_ms, "up", direction)]


def _series(samples, key):
    """取一种坐标的 (t, x, y) 序列：fw=主画面脚底换算到世界，raw=小地图定位。"""
    out = []
    for s in samples:
        v = s.get(key)
        if s.get("t") is not None and v and v[0] is not None and v[1] is not None:
            out.append((float(s["t"]), float(v[0]), float(v[1])))
    return out


def pick_series(samples):
    """用感知发布的定位（x, feet_y）：每帧都有。11-05 P28 实测主画面脚底与它数值相同、走动时还会断帧，
    所以不再优先主画面；纵向按小地图量化约 16–32px，离地 / 落地判断够用。"""
    pose = [(float(s["t"]), float(s["x"]), float(s["y"])) for s in samples
            if s.get("t") is not None and s.get("x") is not None and s.get("y") is not None]
    return ("pose", pose) if len(pose) >= 5 else ("fw", _series(samples, "fw"))


def _x_at(series, t):
    before = [p for p in series if p[0] <= t]
    return (before[-1] if before else series[0])[1] if series else None


def hop_metrics(series, t_jump, t_next, sign):
    """一跳：起跳延迟、离地时长、最高、空中横移；series 为 (t, x, y)，y 向下为正。"""
    base = [p for p in series if t_jump-0.3 <= p[0] <= t_jump] or [p for p in series if p[0] <= t_jump][-3:]
    if not base:
        return {"error": "起跳前没有样本"}
    y0 = max(p[2] for p in base)     # 地面 = 窗口里最低的位置（y 向下），上一跳还没落完的帧不拉高它
    window = [p for p in series if t_jump < p[0] <= t_next]
    takeoff = next((p for p in window if p[2] < y0-RISE_PX), None)
    if takeoff is None:
        return {"jumped": False, "y0": round(y0, 1)}
    after = [p for p in window if p[0] >= takeoff[0]]
    apex = min(after, key=lambda p: p[2])
    landing = next((p for p in after if p[0] > apex[0] and p[2] >= y0-LAND_PX), None)
    out = {"jumped": True, "y0": round(y0, 1), "takeoff_ms": round((takeoff[0]-t_jump)*1000, 1),
           "height": round(y0-apex[2], 1)}
    if landing is not None:
        air = landing[0]-takeoff[0]
        dx = (landing[1]-takeoff[1])*sign
        out.update(air_ms=round(air*1000, 1), air_dx=round(dx, 1),
                   air_speed=round(dx/air, 1) if air > 0 else None,
                   landed_ms=round((landing[0]-t_jump)*1000, 1))
    return out


def walk_speed_before(series, t, sign, span=0.4):
    pts = [p for p in series if t-span <= p[0] <= t]
    if len(pts) < 2 or pts[-1][0]-pts[0][0] < span*.4:
        return None
    return (pts[-1][1]-pts[0][1])*sign/(pts[-1][0]-pts[0][0])


def kills_after(samples, t_attack, x_player, sign, window=KILL_WINDOW_S):
    """攻击后 window 秒内第一次变成死亡（die 动作或空血条）的怪：编号与它在人前方多远。"""
    dead_before = {m[0] for s in samples if s.get("t") is not None and s["t"] <= t_attack
                   for m in s["mobs"] if str(m[3] or "").startswith("die") or m[4]}
    seen, kills = set(), []
    for s in samples:
        if s.get("t") is None or not t_attack < s["t"] <= t_attack+window:
            continue
        for track, mx, _, action, killed, _ in s["mobs"]:
            if track in dead_before or track in seen or not (str(action or "").startswith("die") or killed):
                continue
            seen.add(track)
            ahead = None if mx is None or x_player is None else round((mx-x_player)*sign, 1)
            kills.append({"track_id": track, "ahead": ahead, "after_ms": round((s["t"]-t_attack)*1000, 1)})
    return kills


def nearest_ahead(samples, t_attack, x_player, y_player, sign, far=450., level=40.):
    """出手那一刻前方最近的活怪（同一层）：(编号, 多远)；没有返回 None。用来看空中出手是不是越过了近处的怪。"""
    frame = next((s for s in reversed(samples) if s.get("t") is not None and s["t"] <= t_attack), None)
    if frame is None or x_player is None:
        return None
    best = None
    for track, mx, my, action, killed, fresh in frame["mobs"]:
        if (mx is None or my is None or not fresh or killed or str(action or "").startswith("die")
                or (y_player is not None and abs(my-y_player) > level)):
            continue
        ahead = (mx-x_player)*sign
        if 0 < ahead <= far and (best is None or ahead < best[1]):
            best = (track, round(ahead, 1))
    return best


def _y_ground(series, t):
    before = [p for p in series if t-0.3 <= p[0] <= t]
    return max(p[2] for p in before) if before else None


def analyze(rec):
    events = rec["key_events"]
    samples = [s for s in rec["samples"] if s.get("t") is not None]
    direction = rec["direction"]
    sign = 1 if direction == "right" else -1
    downs = lambda key: [e["t"] for e in events if e["key"] == key and e["down"]]
    t_dir, jumps, attacks = (downs(direction) or [None])[0], downs("jump"), downs("attack")
    source, series = pick_series(samples)
    if t_dir is None or len(series) < 5:
        return {"error": "缺少按键事件或定位样本", "source": source}
    out = {"source": source, "samples": len(series)}
    first = jumps[0] if jumps else (attacks[0] if attacks else t_dir)
    out["walk_speed"] = None if walk_speed_before(series, first, sign) is None else round(
        walk_speed_before(series, first, sign), 1)
    hops = []
    for i, t_jump in enumerate(jumps):
        t_next = jumps[i+1] if i+1 < len(jumps) else series[-1][0]
        hop = hop_metrics(series, t_jump, t_next, sign)
        attack = next((t for t in attacks if t_jump <= t < t_next), None)
        if attack is not None:
            hop["attack_delay_ms"] = round((attack-t_jump)*1000, 1)
            hop["kills"] = kills_after(samples, attack, _x_at(series, attack), sign)
            nearest = nearest_ahead(samples, attack, _x_at(series, attack), _y_ground(series, t_jump), sign)
            hop["nearest"] = None if nearest is None else {"track_id": nearest[0], "ahead": nearest[1]}
            hop["hit_nearest"] = None if nearest is None or not hop["kills"] else any(
                k["track_id"] == nearest[0] for k in hop["kills"])
        if i and hops[-1].get("landed_ms") is not None and hop.get("takeoff_ms") is not None:
            prev_land = jumps[i-1]+hops[-1]["landed_ms"]/1000
            hop["rejump_after_land_ms"] = round((t_jump+hop["takeoff_ms"]/1000-prev_land)*1000, 1)
        hops.append(hop)
    out["hops"] = hops
    if jumps:
        out["cycle_dx"] = round((_x_at(series, jumps[-1])-_x_at(series, jumps[0]))*sign, 1) if len(jumps) > 1 else None
        if len(jumps) > 1:
            out["cycle_speed"] = round(out["cycle_dx"]/(jumps[-1]-jumps[0]), 1)
    elif attacks:
        # 地面对照：攻击后 1 秒实际走了多少，和照原速走比，少走的折算成站住的时间
        t_a = attacks[0]
        speed = out["walk_speed"]
        x_a, x_b = _x_at(series, t_a), _x_at(series, t_a+1.)
        moved = (x_b-x_a)*sign
        out.update(ground_moved_1s=round(moved, 1),
                   ground_stall_ms=round((speed-moved)/speed*1000, 1) if speed else None,
                   kills=kills_after(samples, t_a, x_a, sign))
    return out


def settle_pose():
    time.sleep(SETTLE_S)
    return get("/pose")


def move_to(platform, x):
    pose = get("/pose")
    if pose.get("platform") not in (platform, None):
        post("/navigate", {"platform": platform, "x": x}, timeout=300)
    post("/walk_to", {"x": x}, timeout=60)


def wait_target(direction, timeout_s, near=120., far=380., level=40.):
    """等到前方 near–far 之间、同一层有一只活怪；返回它的编号，超时返回 None。"""
    sign = 1 if direction == "right" else -1
    deadline = time.time()+timeout_s
    while time.time() < deadline:
        p = get("/perception")
        pose = p.get("pose") or {}
        if pose.get("ok") and pose.get("x") is not None:
            for m in p.get("mobs") or ():
                w = m.get("world")
                if (w and m.get("fresh") and not m.get("killed_by_hp") and not str(m.get("action", "")).startswith("die")
                        and near <= (w[0]-pose["x"])*sign <= far and abs(w[1]-pose["feet_y"]) <= level):
                    return m.get("track_id")
        time.sleep(0.1)
    return None


def wait_grounded(platform, timeout_s=3., still_s=.3):
    """等人落在测试平台上、纵向不再变化；11-05 第一次走到起点时人还在半空。"""
    deadline, since, last = time.time()+timeout_s, None, None
    while time.time() < deadline:
        pose = get("/pose")
        y = pose.get("feet_y")
        if pose.get("platform") == platform and y is not None and (last is None or abs(y-last) < 1):
            since = since or time.time()
            if time.time()-since >= still_s:
                return pose
        else:
            since = None
        last = y
        time.sleep(.05)
    raise RuntimeError(f"{timeout_s}s 内没在平台 {platform} 上站稳")


def trial(mode, direction, events, extra, args):
    check_ready()
    wait_grounded(args.platform)
    target = None
    if getattr(args, "target", False):
        target = wait_target(direction, args.target_wait)
        if target is None:
            print(f"[{mode}] {direction} {extra} -> 等 {args.target_wait}s 前方没有怪，跳过")
            return None
    start = settle_pose() if not target else get("/pose")
    poller = Poller()
    poller.start()
    steps = timeline_steps(events)
    try:
        r = post("/experiment", {"steps": steps, "pre_ms": 300, "post_ms": args.post_ms,
                                 "fps": args.fps, "label": f"jumpthrow-{mode}"}, timeout=60)
    finally:
        time.sleep(0.1)
        poller.stop_flag.set()
        poller.join(2)
    end = settle_pose()
    meta = json.loads((Path(r["dir"]) / "meta.json").read_text(encoding="utf-8"))
    rec = {"t": time.time(), "mode": mode, "direction": direction, "tag": args.tag, "target": target, **extra,
           "steps": steps, "exp_dir": r["dir"], "key_events": meta["key_events"], "samples": poller.samples,
           "start": {k: start.get(k) for k in ("raw", "x", "feet_y", "platform")},
           "end": {k: end.get(k) for k in ("raw", "x", "feet_y", "platform")}}
    rec["result"] = analyze(rec)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"[{mode}] {direction} {extra} -> {brief(rec['result'])}")
    if end.get("platform") != args.platform:
        raise RuntimeError(f"落到了平台 {end.get('platform')}（不是 {args.platform}），停下检查场地")
    return rec


def brief(res):
    if res.get("error"):
        return res["error"]
    parts = [f"走速{res.get('walk_speed')}"]
    for i, h in enumerate(res.get("hops", [])):
        if not h.get("jumped"):
            parts.append(f"#{i} 没离地")
            continue
        kills = h.get("kills")
        parts.append(f"#{i} 起跳{h.get('takeoff_ms')}ms 高{h.get('height')} 空中{h.get('air_ms')}ms "
                     f"横移{h.get('air_dx')} 速{h.get('air_speed')}"
                     + (f" 攻击@{h['attack_delay_ms']}ms" if "attack_delay_ms" in h else "")
                     + (f" 击杀{[k['ahead'] for k in kills]}" if kills else " 无击杀" if kills is not None else "")
                     + (f" 最近怪{h['nearest']['ahead']}" if h.get("nearest") else "")
                     + (" 打中最近" if h.get("hit_nearest") else " 越过最近" if h.get("hit_nearest") is False else "")
                     + (f" 落地→再起跳{h['rejump_after_land_ms']}ms" if "rejump_after_land_ms" in h else ""))
    if res.get("cycle_speed") is not None:
        parts.append(f"连跳均速{res['cycle_speed']}")
    if "ground_moved_1s" in res:
        parts.append(f"地面打一下后1s走{res['ground_moved_1s']} 折合站住{res.get('ground_stall_ms')}ms "
                     f"击杀{[k['ahead'] for k in res.get('kills') or []]}")
    return f"[{res.get('source')}] " + " ".join(parts)


def starts(args):
    """左右交替：向右从 lo 起，向左从 hi 起。"""
    return (("right", args.lo), ("left", args.hi))


def run_baseline(args):
    for rep in range(args.reps):
        direction, x = starts(args)[rep % 2]
        move_to(args.platform, x)
        trial("baseline", direction, jump_throw_events(direction, args.lead, 0, attack=False),
              {"rep": rep, "lead_set": args.lead}, args)


def run_delay(args):
    for delay in [int(v) for v in args.delays.split(",")]:
        for rep in range(args.reps):
            direction, x = starts(args)[rep % 2]
            move_to(args.platform, x)
            trial("delay", direction, jump_throw_events(direction, args.lead, delay),
                  {"rep": rep, "lead_set": args.lead, "delay_set": delay}, args)


def run_ground(args):
    for rep in range(args.reps):
        direction, x = starts(args)[rep % 2]
        move_to(args.platform, x)
        trial("ground", direction, ground_events(direction, args.lead),
              {"rep": rep, "lead_set": args.lead}, args)


def run_chain(args):
    for period in [int(v) for v in args.periods.split(",")]:
        for rep in range(args.reps):
            direction, x = starts(args)[rep % 2]
            move_to(args.platform, x)
            trial("chain", direction, jump_throw_events(direction, args.lead, args.delay, hops=args.hops,
                                                       period_ms=period),
                  {"rep": rep, "lead_set": args.lead, "delay_set": args.delay, "period": period, "hops": args.hops},
                  args)


def run_analyze(args):
    if not OUT.is_file():
        print("没有记录")
        return
    groups = {}
    for line in OUT.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        if args.tag and rec.get("tag") != args.tag:
            continue
        res = analyze(rec)
        key = (rec["mode"], rec.get("delay_set"), rec.get("period"))
        groups.setdefault(key, []).append(res)

    def stat(values):
        values = [v for v in values if isinstance(v, (int, float))]
        return "—" if not values else f"{statistics.median(values):.0f} [{min(values):.0f},{max(values):.0f}]"

    print("模式 攻击延迟 周期 | 次数 离地 有击杀 打中最近/有最近 起跳ms 高度 空中ms 空中横移 空中速度 走速 落地→再跳ms 连跳均速 地面站住ms")
    for key, rs in sorted(groups.items(), key=lambda kv: [str(v) for v in kv[0]]):
        hops = [h for r in rs for h in r.get("hops", [])]
        up = [h for h in hops if h.get("jumped")]
        killed = sum(bool(h.get("kills")) for h in hops) + sum(bool(r.get("kills")) for r in rs)
        print(" ".join("-" if v is None else str(v) for v in key),
              f"| {len(rs)} {len(up)}/{len(hops)} {killed}",
              f"{sum(h.get('hit_nearest') is True for h in hops)}/{sum(h.get('hit_nearest') is not None for h in hops)}",
              stat(h.get("takeoff_ms") for h in up), stat(h.get("height") for h in up),
              stat(h.get("air_ms") for h in up), stat(h.get("air_dx") for h in up),
              stat(h.get("air_speed") for h in up), stat(r.get("walk_speed") for r in rs),
              stat(h.get("rejump_after_land_ms") for h in up), stat(r.get("cycle_speed") for r in rs),
              stat(r.get("ground_stall_ms") for r in rs))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("baseline", "delay", "ground", "chain", "analyze"):
        p = sub.add_parser(name)
        p.add_argument("--tag", default="", help="本轮标签；analyze 时只汇总该标签")
        if name == "analyze":
            continue
        p.add_argument("--platform", type=int, required=True)
        p.add_argument("--lo", type=float, required=True, help="向右起跳的起点 x")
        p.add_argument("--hi", type=float, required=True, help="向左起跳的起点 x")
        p.add_argument("--reps", type=int, default=4)
        p.add_argument("--lead", type=int, default=600, help="按住方向键走多久再起跳（先走到全速，也用来量走速）")
        p.add_argument("--fps", type=int, default=30, help="实验录帧率；30 帧便于事后逐帧看是不是空中出手")
        p.add_argument("--post-ms", type=int, default=600)
        p.add_argument("--target", action="store_true", help="等前方 120–380px 有怪才起跳，用击杀确认打中")
        p.add_argument("--target-wait", type=float, default=15.)
        if name == "delay":
            p.add_argument("--delays", default="0,16,33,50,80,120")
        if name == "chain":
            p.add_argument("--delay", type=int, default=33)
            p.add_argument("--periods", default="650,700,750")
            p.add_argument("--hops", type=int, default=2)
    args = ap.parse_args()
    runner = {"baseline": run_baseline, "delay": run_delay, "ground": run_ground, "chain": run_chain,
              "analyze": run_analyze}[args.mode]
    try:
        runner(args)
    except RuntimeError as exc:
        print("停止:", exc)
        return 1
    except KeyboardInterrupt:
        post("/stop", {})
        print("已急停")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
