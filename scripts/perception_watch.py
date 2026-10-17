"""只读感知采样：身份来源/漏识别统计；--shots 5 表示每五秒保存同帧 overlay。

python scripts/perception_watch.py --seconds 600 --jsonl .runtime/player-watch.jsonl
结束时打印 found 比例、身份分布、处理耗时 p50/p95，可直接作为实机验收记录。
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call


def summarize(rows):
    latencies = sorted(r["ms"] for r in rows if isinstance(r.get("ms"), (int, float)))
    def pct(p):
        return latencies[min(len(latencies)-1, max(0, int(len(latencies)*p)))] if latencies else None
    found = sum(bool(r.get("player")) for r in rows)
    return {"samples": len(rows), "found_ratio": round(found/len(rows), 4) if rows else None,
            "identity": dict(Counter(r.get("identity") for r in rows)),
            "source": dict(Counter(r.get("source") for r in rows)),
            "missing": sum(not r.get("player") for r in rows),
            "stale": sum(bool(r.get("stale")) for r in rows),
            "errors": sum(bool(r.get("error")) for r in rows),
            "ms_p50": round(pct(.5), 2) if pct(.5) is not None else None,
            "ms_p95": round(pct(.95), 2) if pct(.95) is not None else None,
            "note": "只读采样：found 为假也可能是画面无角色/切图/过场，需结合截图判断"}


def watch(seconds=30, shots=0, jsonl=None):
    end, last_shot = time.perf_counter()+seconds, 0.
    rows = []
    while time.perf_counter() < end:
        code, body, _ = call("GET", "/perception")
        result = json.loads(body)
        player = result.get("player", {})
        row = {"code": code, "frame": result.get("frame_id"), "player": player.get("found"),
               "identity": player.get("identity"), "source": player.get("source"),
               "center": player.get("nametag_center"), "score": player.get("score"),
               "mobs": len(result.get("mobs", [])), "in_range": result.get("attack", {}).get("in_range"),
               "fps": result.get("fps"), "ms": result.get("processing_ms"),
               "stale": result.get("stale"), "error": result.get("error")}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        if shots and time.perf_counter()-last_shot >= shots:
            code, png, _ = call("GET", "/frame?overlay=1")
            if code == 200:
                out = ROOT/".runtime/shots"
                out.mkdir(exist_ok=True)
                (out/f"m4-{datetime.now():%Y%m%d-%H%M%S-%f}.png").write_bytes(png)
            last_shot = time.perf_counter()
        time.sleep(.5)
    summary = summarize(rows)
    if jsonl:
        path = Path(jsonl)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rows), encoding='utf-8')
        summary['jsonl'] = str(path)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--shots", type=float, default=0)
    p.add_argument("--jsonl", type=Path)
    a = p.parse_args()
    watch(a.seconds, a.shots, a.jsonl)
