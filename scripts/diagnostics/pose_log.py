"""按固定频率记录 /pose 到 JSONL（实时验证用）。python scripts/diagnostics/pose_log.py out.jsonl --seconds 180 --hz 10"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.bridge import call  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=180)
    ap.add_argument("--hz", type=float, default=10)
    a = ap.parse_args()
    t0 = time.time()
    with open(a.out, "w", encoding="utf-8") as f:
        while time.time() - t0 < a.seconds:
            code, body, _ = call("GET", "/pose", timeout=2)
            if code == 200:
                f.write(json.dumps({"t": round(time.time() - t0, 2), **json.loads(body)},
                                   ensure_ascii=False) + "\n")
                f.flush()
            time.sleep(1 / a.hz)
    return 0


if __name__ == "__main__":
    sys.exit(main())
