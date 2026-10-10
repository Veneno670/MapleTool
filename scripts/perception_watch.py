"""每秒两次读取感知摘要；--shots 5 表示每五秒保存同帧 overlay。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call


def watch(seconds=30, shots=0):
    end, last_shot = time.perf_counter()+seconds, 0.
    while time.perf_counter() < end:
        code, body, _ = call("GET", "/perception")
        result = json.loads(body)
        print(json.dumps({"code": code, "frame": result.get("frame_id"), "player":result.get("player", {}).get("found"),
                          "mobs":len(result.get("mobs", [])), "in_range":result.get("attack", {}).get("in_range"),
                          "fps":result.get("fps"), "ms":result.get("processing_ms"), "stale":result.get("stale"),
                          "error":result.get("error")}, ensure_ascii=False), flush=True)
        if shots and time.perf_counter()-last_shot >= shots:
            code, png, _ = call("GET", "/frame?overlay=1")
            if code == 200:
                out = ROOT/".runtime/shots"
                out.mkdir(exist_ok=True)
                (out/f"m4-{datetime.now():%Y%m%d-%H%M%S-%f}.png").write_bytes(png)
            last_shot = time.perf_counter()
        time.sleep(.5)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--shots", type=float, default=0)
    a = p.parse_args()
    watch(a.seconds, a.shots)
