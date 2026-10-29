"""斜跳抓绳对照实验：从绳一侧不同助跑距离起跑，统计抓住率。

python scripts/experiments/exp_rope_grab.py --platform 14 --rope-x 134 --side 1 --offsets 50,60,70,85,100 --reps 4
side=1 表示从绳右侧向左跑；抓住后按↓下爬回到平台再进行下一次。结果追加到 .runtime/exp_rope_grab.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call  # noqa: E402


def post(path, body, timeout=60):
    code, data, _ = call("POST", path, body, timeout=timeout)
    r = json.loads(data)
    if code != 200:
        raise RuntimeError(f"{path} {code} {r}")
    return r


def pose():
    code, data, _ = call("GET", "/pose")
    return json.loads(data)


def foreground() -> bool:
    code, data, _ = call("GET", "/status")
    return json.loads(data)["window"]["foreground"]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", type=int, required=True)
    ap.add_argument("--rope-x", type=float, required=True)
    ap.add_argument("--side", type=int, choices=(-1, 1), required=True)
    ap.add_argument("--offsets", default="50,60,70,85,100")
    ap.add_argument("--reps", type=int, default=4)
    ap.add_argument("--run-ms", type=int, default=250)
    ap.add_argument("--cross-ms", type=int, default=500)
    a = ap.parse_args()
    run_key = "left" if a.side > 0 else "right"
    out = ROOT / ".runtime" / "exp_rope_grab.jsonl"
    summary = {}
    for off in [float(v) for v in a.offsets.split(",")]:
        hits = 0
        for rep in range(a.reps):
            if not foreground():
                print("游戏不在前台，停止")
                return 1
            if pose().get("platform") != a.platform:
                post("/navigate", {"platform": a.platform}, timeout=300)
            post("/walk_to", {"x": a.rope_x + a.side * off})
            time.sleep(0.6)                                  # 停稳
            start = pose()
            post("/actions", {"steps": [
                {"down": run_key}, {"wait": a.run_ms}, {"down": "up"}, {"tap": "jump", "ms": 80},
                {"wait": a.cross_ms}, {"up": run_key}, {"wait": 400}, {"up": "up"}]})
            time.sleep(0.3)
            end = pose()
            grabbed = end.get("rope") is not None
            hits += grabbed
            rec = {"t": time.time(), "offset": off, "rep": rep, "run_ms": a.run_ms,
                   "start_x": start.get("x"), "end": {k: end.get(k) for k in ("x", "feet_y", "platform", "rope")},
                   "grabbed": grabbed}
            with open(out, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"offset={off:>5} rep={rep} start_x={start.get('x')} -> "
                  f"{'抓住' if grabbed else '未抓住'} end={rec['end']}")
            if grabbed:                                      # 下爬回到平台
                post("/actions", {"steps": [{"down": "down"}, {"wait": 4000}, {"up": "down"}]})
                time.sleep(0.5)
        summary[off] = f"{hits}/{a.reps}"
    print("抓住率:", summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
