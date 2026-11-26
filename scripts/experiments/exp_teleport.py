"""快速移动（瞬移）标定实验：按键时间戳 + 实验期间高频轮询的定位，逐次分析预走、位移、延迟。

场地默认天空之城 200000000（无怪、P80 无遮挡段 x -219..1412）。需在控制台勾选「允许控制」，
角色配置 input.keys.teleport 已载入（改配置后要重启 MapleTool）。

python scripts/experiments/exp_teleport.py lead --leads 0,10,20,30,50,80 --reps 6
python scripts/experiments/exp_teleport.py horizontal --lead 20 --reps 20
python scripts/experiments/exp_teleport.py interval --lead 20 --gaps 100,200,300,500 --reps 4
python scripts/experiments/exp_teleport.py vertical --platform 80 --x 130 --dir up --reps 10
python scripts/experiments/exp_teleport.py edge --platform 62 --edge-x 42 --side -1 --offsets 20,60,100,140 --reps 3
python scripts/experiments/exp_teleport.py air --lead 20 --reps 6
python scripts/experiments/exp_teleport.py edge --platform 71 --edge-x 1400 --side 1 --offsets 10,30,50,70 --reps 4 --lead 10   # 朝向上 60px 的墙瞬移（P71→P69 台阶）
python scripts/experiments/exp_teleport.py analyze            # 汇总 .runtime/exp_teleport.jsonl

每次结果追加到 .runtime/exp_teleport.jsonl（含原始轮询样本，可重新分析）。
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

OUT = ROOT / ".runtime" / "exp_teleport.jsonl"
MAP_ID = "200000000"
TAP_MS = 60
JUMP_DX = 60          # 相邻两帧水平跳变超过此值视为瞬移（走路 1 帧只有几 px）
JUMP_DY = 30
SETTLE_S = 0.6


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


def check_ready(map_any=False):
    status = get("/status")
    if not (status.get("window") or {}).get("foreground"):
        raise RuntimeError("游戏不在前台")
    if not status.get("allowed"):
        raise RuntimeError("控制台未勾选「允许控制」")
    if "teleport" not in (status.get("input") or {}).get("keys", {}):
        raise RuntimeError("未载入瞬移键 input.keys.teleport：改角色配置后需重启 MapleTool")
    if not map_any:
        current = str(get("/patrol/routes").get("map_id"))
        if current != MAP_ID:
            raise RuntimeError(f"当前地图 {current}，实验场地是 {MAP_ID}（--map-any 跳过检查）")


class Poller(threading.Thread):
    """实验期间轮询 /perception：画面时间戳（perf_counter，与按键事件同一时钟）+ 定位。"""

    def __init__(self, period=1 / 60):
        super().__init__(daemon=True, name="TeleportPoller")
        self.period, self.samples, self.stop_flag = period, [], threading.Event()

    def run(self):
        last = None
        while not self.stop_flag.is_set():
            try:
                p = get("/perception")
            except Exception:  # noqa: BLE001 - 轮询偶发失败不影响按键
                p = {}
            pose = p.get("pose") or {}
            if p.get("frame_id") != last and pose.get("ok") and pose.get("raw"):
                last = p.get("frame_id")
                self.samples.append([p.get("timestamp"), pose["raw"][0], pose["raw"][1], pose.get("x"),
                                     pose.get("feet_y"), pose.get("platform"), pose.get("rope")])
            time.sleep(self.period)


def settle_pose():
    time.sleep(SETTLE_S)
    return get("/pose")


def move_to(platform, x):
    # 平台判定偶尔为空（定位脚点偏离表面）：多读几次；仍为空就照常导航，
    # 不能假定还在目标平台上（上下瞬移后人在别的平台，直接走位会走错层）
    # 200000000 小地图纵向量化会让 P80 脚点低 20px+ → 平台空、导航直接失败；原地小跳/挪一步重读
    for i in range(8):
        pose = get("/pose")
        if pose.get("platform") is not None:
            break
        nudge = [{"tap": "jump", "ms": 80}, {"wait": 900}] if i % 2 else \
                [{"down": "right" if i % 4 == 0 else "left"}, {"wait": 120}, {"up": "right" if i % 4 == 0 else "left"}]
        post("/actions", {"steps": nudge})
        time.sleep(0.4)
    if pose.get("platform") != platform:
        r = post("/navigate", {"platform": platform, "x": x}, timeout=300)
        if not r.get("ok"):
            # 平台判空但横坐标可读（如台阶瞬移落到 P69，脚点低 25px）：按横坐标盲走过去，常会走下台阶回到目标平台
            pose = get("/pose")
            if pose.get("x") is None or abs(pose["x"] - x) <= 30:
                raise RuntimeError(f"导航到 P{platform} 失败: {r.get('reason')}")
            key = "left" if pose["x"] > x else "right"
            hold = int(min(abs(pose["x"] - x) / 120 * 1000, 3000))
            post("/actions", {"steps": [{"down": key}, {"wait": hold}, {"up": key}]})
        pose = settle_pose()
        if pose.get("platform") != platform:
            raise RuntimeError(f"导航后不在 P{platform}（读到 {pose.get('platform')}）")
    post("/walk_to", {"x": x}, timeout=60)


def teleport_steps(direction, lead_ms, gaps=(), hold_after_ms=60, jump_first_ms=None):
    """先按方向键，等 lead 再点瞬移键；gaps 为额外瞬移前的间隔；最后松方向键。"""
    steps = []
    if jump_first_ms is not None:
        steps += [{"tap": "jump", "ms": 80}, {"wait": jump_first_ms}]
    steps += [{"down": direction}]
    if lead_ms:
        steps.append({"wait": lead_ms})
    steps.append({"tap": "teleport", "ms": TAP_MS})
    for gap in gaps:
        steps += [{"wait": gap}, {"tap": "teleport", "ms": TAP_MS}]
    steps += [{"wait": hold_after_ms}, {"up": direction}]
    return steps


def analyze(rec):
    """从按键事件与轮询样本算出：预走、瞬移位移、延迟、松键后滑动、跳变次数。"""
    events, samples = rec["key_events"], [s for s in rec["samples"] if s[0] is not None]
    direction = rec["direction"]
    t_dir = next((e["t"] for e in events if e["key"] == direction and e["down"]), None)
    t_tps = [e["t"] for e in events if e["key"] == "teleport" and e["down"]]
    t_up = next((e["t"] for e in events if e["key"] == direction and not e["down"]), None)
    if t_dir is None or not t_tps or len(samples) < 3:
        return {"error": "缺少按键事件或定位样本"}
    before = [s for s in samples if s[0] <= t_dir]
    x0 = statistics.median(s[1] for s in before[-5:]) if before else samples[0][1]
    y0 = statistics.median(s[2] for s in before[-5:]) if before else samples[0][2]
    jumps = []
    for a, b in zip(samples, samples[1:]):
        if b[0] >= t_tps[0] and (abs(b[1] - a[1]) >= JUMP_DX or abs(b[2] - a[2]) >= JUMP_DY):
            jumps.append({"t": b[0], "dx": round(b[1] - a[1], 1), "dy": round(b[2] - a[2], 1),
                          "x_before": a[1], "y_before": a[2], "x_after": b[1], "y_after": b[2],
                          "platform_after": b[5], "frame_gap_ms": round((b[0] - a[0]) * 1000, 1)})
    sign = {"right": 1, "left": -1}.get(direction, 0)
    out = {"lead_ms": round((t_tps[0] - t_dir) * 1000, 1), "teleports_pressed": len(t_tps),
           "jumps": len(jumps), "end_x": samples[-1][1], "end_y": samples[-1][2],
           "end_dx": round(samples[-1][1] - x0, 1), "end_dy": round(samples[-1][2] - y0, 1),
           "end_platform": samples[-1][5], "end_rope": samples[-1][6]}
    if jumps:
        first = jumps[0]
        out.update(pre_walk=round((first["x_before"] - x0) * (sign or 1), 1),
                   jump_dx=first["dx"], jump_dy=first["dy"],
                   latency_ms=round((first["t"] - t_tps[0]) * 1000, 1),
                   latency_res_ms=first["frame_gap_ms"],
                   direction_ok=(first["dx"] * sign > 0) if sign else (first["dy"] * (-1 if direction == "up" else 1) > 0),
                   post_drift=round((samples[-1][1] - jumps[-1]["x_after"]) * (sign or 1), 1),
                   total_dx=round(samples[-1][1] - x0, 1), total_dy=round(samples[-1][2] - y0, 1),
                   jump_times_ms=[round((j["t"] - t_tps[0]) * 1000, 1) for j in jumps])
    if t_up is not None:
        out["hold_ms"] = round((t_up - t_dir) * 1000, 1)
    return out


def trial(mode, direction, steps, extra, args):
    check_ready(args.map_any)
    start = settle_pose()
    poller = Poller()
    poller.start()
    try:
        r = post("/experiment", {"steps": steps, "pre_ms": 200, "post_ms": args.post_ms,
                                 "fps": args.fps, "label": f"teleport-{mode}"}, timeout=60)
    finally:
        time.sleep(0.1)
        poller.stop_flag.set()
        poller.join(2)
    end = settle_pose()
    meta = json.loads((Path(r["dir"]) / "meta.json").read_text(encoding="utf-8"))
    rec = {"t": time.time(), "mode": mode, "direction": direction, "tag": args.tag, **extra, "steps": steps,
           "exp_dir": r["dir"], "key_events": meta["key_events"], "samples": poller.samples,
           "start": {k: start.get(k) for k in ("raw", "x", "feet_y", "platform", "rope")},
           "end": {k: end.get(k) for k in ("raw", "x", "feet_y", "platform", "rope")}}
    rec["result"] = analyze(rec)
    with OUT.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    res = rec["result"]
    print(f"[{mode}] {direction} {extra} -> 跳变{res.get('jumps')} 预走{res.get('pre_walk')} "
          f"位移{res.get('jump_dx')}/{res.get('jump_dy')} 延迟{res.get('latency_ms')}ms "
          f"(±{res.get('latency_res_ms')}) 松键后滑{res.get('post_drift')} 终点P{res.get('end_platform')}"
          f"{' 绳' + str(res.get('end_rope')) if res.get('end_rope') is not None else ''}")
    return rec


def horizontal_starts(args):
    """左右交替：向右从 lo 起跳，向左从 hi 起跳，两端都留足 150 + 预走余量。"""
    return (("right", args.lo), ("left", args.hi))


def run_lead(args):
    for lead in [int(v) for v in args.leads.split(",")]:
        for rep in range(args.reps):
            direction, x = horizontal_starts(args)[rep % 2]
            move_to(args.platform, x)
            trial("lead", direction, teleport_steps(direction, lead, hold_after_ms=args.hold_after), {"lead_set": lead, "rep": rep}, args)


def run_horizontal(args):
    for rep in range(args.reps):
        direction, x = horizontal_starts(args)[rep % 2]
        move_to(args.platform, x)
        trial("horizontal", direction, teleport_steps(direction, args.lead, hold_after_ms=args.hold_after), {"lead_set": args.lead, "rep": rep}, args)


def run_interval(args):
    for gap in [int(v) for v in args.gaps.split(",")]:
        for rep in range(args.reps):
            direction, x = horizontal_starts(args)[rep % 2]
            move_to(args.platform, x)
            trial("interval", direction, teleport_steps(direction, args.lead, gaps=(gap,), hold_after_ms=args.hold_after),
                  {"lead_set": args.lead, "gap": gap, "rep": rep}, args)


def run_vertical(args):
    for rep in range(args.reps):
        move_to(args.platform, args.x)
        rec = trial("vertical", args.dir, teleport_steps(args.dir, args.lead, hold_after_ms=args.hold_after),
                    {"lead_set": args.lead, "from_platform": args.platform, "x_set": args.x, "rep": rep}, args)
        if rec["end"].get("rope") is not None:          # 误抓绳：爬下回到起点平台
            post("/actions", {"steps": [{"down": "down"}, {"wait": 4000}, {"up": "down"}]})


def run_edge(args):
    for off in [float(v) for v in args.offsets.split(",")]:
        for rep in range(args.reps):
            direction = "right" if args.side > 0 else "left"
            move_to(args.platform, args.edge_x - args.side * off)
            trial("edge", direction, teleport_steps(direction, args.lead, hold_after_ms=args.hold_after),
                  {"lead_set": args.lead, "platform": args.platform, "edge_x": args.edge_x,
                   "offset": off, "rep": rep}, args)


def run_air(args):
    for rep in range(args.reps):
        direction, x = horizontal_starts(args)[rep % 2]
        move_to(args.platform, x)
        trial("air", direction, teleport_steps(direction, args.lead, jump_first_ms=args.air_ms, hold_after_ms=args.hold_after),
              {"lead_set": args.lead, "air_ms": args.air_ms, "rep": rep}, args)


def run_analyze(args):
    if not OUT.is_file():
        print("没有记录")
        return
    groups = {}
    for line in OUT.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        res = analyze(rec)
        if args.tag and rec.get("tag") != args.tag:
            continue
        key = (rec["mode"], rec["direction"], rec.get("lead_set"), rec.get("gap"), rec.get("offset"),
               rec.get("from_platform"))
        groups.setdefault(key, []).append(res)

    def stat(values):
        values = [v for v in values if isinstance(v, (int, float))]
        if not values:
            return "—"
        return f"{statistics.median(values):.0f} [{min(values):.0f},{max(values):.0f}]"

    print("模式 方向 提前量 间隔 离边 起点 | 次数 生效 方向对 预走 位移x 位移y 延迟ms 松键滑 终点dx 终点dy 终点平台")
    for key, rs in sorted(groups.items(), key=lambda kv: [str(v) for v in kv[0]]):
        ok = [r for r in rs if r.get("jumps")]
        ends = sorted({r.get("end_platform") for r in rs}, key=str)
        print(" ".join(str(v) if v is not None else "-" for v in key),
              f"| {len(rs)} {len(ok)} {sum(bool(r.get('direction_ok')) for r in ok)}",
              stat(r.get("pre_walk") for r in ok), stat(r.get("jump_dx") for r in ok),
              stat(r.get("jump_dy") for r in ok), stat(r.get("latency_ms") for r in ok),
              stat(r.get("post_drift") for r in ok), stat(r.get("end_dx") for r in rs),
              stat(r.get("end_dy") for r in rs), ends)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("lead", "horizontal", "interval", "vertical", "edge", "air", "analyze"):
        p = sub.add_parser(name)
        p.add_argument("--map-any", action="store_true")
        p.add_argument("--tag", default="", help="本轮标签；analyze 时只汇总该标签")
        p.add_argument("--fps", type=int, default=2, help="实验录帧率；分析不依赖画面，默认只留少量帧")
        p.add_argument("--post-ms", type=int, default=900)
        p.add_argument("--reps", type=int, default=6)
        p.add_argument("--lead", type=int, default=20)
        p.add_argument("--hold-after", type=int, default=60, help="点瞬移键后再按住方向键多久；越长落地后越会继续走")
        p.add_argument("--platform", type=int, default=80)
        p.add_argument("--lo", type=float, default=350, help="向右瞬移的起点 x")
        p.add_argument("--hi", type=float, default=1000, help="向左瞬移的起点 x")
        if name == "lead":
            p.add_argument("--leads", default="0,10,20,30,50,80")
        if name == "interval":
            p.add_argument("--gaps", default="100,200,300,500")
        if name == "vertical":
            p.add_argument("--x", type=float, required=True)
            p.add_argument("--dir", choices=("up", "down"), required=True)
        if name == "edge":
            p.add_argument("--edge-x", type=float, required=True)
            p.add_argument("--side", type=int, choices=(-1, 1), required=True)
            p.add_argument("--offsets", default="20,60,100,140")
        if name == "air":
            p.add_argument("--air-ms", type=int, default=150, help="起跳后多久按方向键")
    args = ap.parse_args()
    runner = {"lead": run_lead, "horizontal": run_horizontal, "interval": run_interval,
              "vertical": run_vertical, "edge": run_edge, "air": run_air, "analyze": run_analyze}[args.mode]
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
