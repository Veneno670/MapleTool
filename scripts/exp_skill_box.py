"""雷电术标定录像；只在显式运行的有限实验内施法，不是战斗控制器。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call


def experiment(kind, count=1):
    if kind not in ("single", "interval") or not 1 <= count <= 20:
        raise ValueError("kind/count 无效")
    results = []
    for i in range(count):
        code, raw, _ = call("GET", "/status")
        status = json.loads(raw)
        if code != 200 or not status["allowed"] or not (status.get("window") or {}).get("foreground"):
            raise RuntimeError("标定要求允许控制且游戏在前台")
        steps = [{"tap":"attack", "ms":50}]
        if kind == "interval":
            steps = [{"tap":"attack", "ms":50}, {"wait":50}] * 50
        code, raw, _ = call("POST", "/experiment", {"steps":steps, "pre_ms":1500, "post_ms":1500,
                           "fps":30, "label":f"m4-thunderbolt-{kind}-{i+1}"}, timeout=30)
        result = json.loads(raw)
        if code != 200 or result.get("result", {}).get("error"):
            raise RuntimeError(str(result))
        results.append({"before":status["pose"], **result})
        print(result, flush=True)
    out = ROOT/".runtime/m4-work"/f"skill-{kind}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=["single", "interval"])
    p.add_argument("--count", type=int, default=1)
    a = p.parse_args()
    print(experiment(a.kind, a.count))
