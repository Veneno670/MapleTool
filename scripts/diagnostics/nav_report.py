"""调用 /navigate 并打印精简报告。python scripts/diagnostics/nav_report.py <平台> [--x X]"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.bridge import call  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("platform", type=int)
    ap.add_argument("--x", type=float)
    ap.add_argument("--samples", action="store_true")
    a = ap.parse_args()
    code, body, _ = call("POST", "/navigate", {"platform": a.platform, "x": a.x}, timeout=300)
    r = json.loads(body)
    if code != 200:
        print(code, r)
        return 1
    print(f"ok={r['ok']} {r['reason']} final=P{r['final_platform']}")
    for s in r["steps"]:
        print(f"  {s['action']}/{s['dir']} P{s['from']}->P{s['to']} ok={s['ok']} "
              f"landed=P{s['landed']} {s['elapsed']}s {s['reason']}")
        if a.samples:
            for x in s["samples"]:
                print("     ", x)
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
