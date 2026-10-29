"""全图随机导航回归：随机抽目标平台连续导航，统计每类动作边的首试成功率。

python scripts/diagnostics/nav_regression.py --n 15 [--seed 1] [--out .runtime/nav_regression.jsonl]
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call  # noqa: E402


def foreground() -> bool:
    code, body, _ = call("GET", "/status")
    return code == 200 and json.loads(body)["window"]["foreground"]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--seed", type=int, default=int(time.time()))
    ap.add_argument("--out", default=str(ROOT / ".runtime" / "nav_regression.jsonl"))
    a = ap.parse_args()

    graph = json.loads((ROOT / "data/maps/103010000/topology.json").read_text(encoding="utf-8"))["graph"]
    ins = {e["target"] for e in graph["edges"]}
    outs = {e["source"] for e in graph["edges"]}
    candidates = sorted(p["id"] for p in graph["platforms"] if p["id"] in ins and p["id"] in outs)
    rng = random.Random(a.seed)
    print(f"seed={a.seed} 候选平台 {len(candidates)} 个")

    stats = collections.defaultdict(lambda: [0, 0])     # action -> [首试成功, 首试总数]
    reached = 0
    with open(a.out, "a", encoding="utf-8") as fp:
        for i in range(a.n):
            if not foreground():
                print("游戏不在前台，停止")
                break
            goal = rng.choice(candidates)
            code, body, _ = call("POST", "/navigate", {"platform": goal}, timeout=300)
            r = json.loads(body)
            if code != 200:
                print(i, goal, code, r)
                break
            if not r["steps"] and not r["ok"]:
                print(f"[{i + 1}/{a.n}] ->P{goal} 未执行：{r['reason']}，停止")
                break
            reached += bool(r["ok"])
            fp.write(json.dumps({"t": time.time(), "goal": goal, **r}, ensure_ascii=False) + "\n")
            seen = set()
            for s in r["steps"]:
                key = (s["from"], s["to"], s["action"])
                if key in seen:                         # 同一条边的重试不计入首试
                    continue
                seen.add(key)
                stats[s["action"]][1] += 1
                stats[s["action"]][0] += bool(s["ok"])
            fails = [f"{s['action']} P{s['from']}->P{s['to']}: {s['reason']}"
                     for s in r["steps"] if not s["ok"]]
            print(f"[{i + 1}/{a.n}] ->P{goal} ok={r['ok']} final=P{r['final_platform']} "
                  f"steps={len(r['steps'])}" + (f"  失败: {fails}" if fails else ""))
    print(f"到达 {reached}/{i + 1}")
    for action, (ok, n) in sorted(stats.items()):
        print(f"  {action:<11} 首试 {ok}/{n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
