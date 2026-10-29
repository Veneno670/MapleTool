"""只读感知采样：人物识别状态/位置可用率统计；--shots 5 表示每五秒保存同帧 overlay。

python scripts/diagnostics/perception_watch.py --seconds 600 --jsonl .runtime/player-watch.jsonl
结束时打印可见比例、身份/位置分布、处理耗时 p50/p95，可直接作为实机验收记录。
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call


def _error_half(row):
    error = row.get("error_screen")
    if not isinstance(error, (list, tuple)) or len(error) != 2:
        return None
    try:
        values = [float(v) for v in error]
    except (TypeError, ValueError):
        return None
    return max(values) if all(v == v for v in values) else None


def summarize(rows):
    latencies = sorted(r["ms"] for r in rows if isinstance(r.get("ms"), (int, float)))
    errors = sorted(v for v in (_error_half(r) for r in rows) if isinstance(v, (int, float)))
    def pct(values, p):
        return values[min(len(values)-1, max(0, int(len(values)*p)))] if values else None
    seen = sum(bool(r.get("seen")) for r in rows)
    usable = sum(r.get("position") in ("visual", "estimated") for r in rows)
    return {"samples": len(rows), "seen_ratio": round(seen/len(rows), 4) if rows else None,
            "identity": dict(Counter(r.get("identity") for r in rows)),
            "position": dict(Counter(r.get("position") for r in rows)),
            "evidence": dict(Counter(r.get("evidence") for r in rows)),
            "reason": dict(Counter(r.get("reason") for r in rows)),
            "missing": sum(not r.get("self") for r in rows),
            "stale": sum(bool(r.get("stale")) for r in rows),
            "errors": sum(bool(r.get("error")) for r in rows),
            "position_usable_ratio": round(usable/len(rows), 4) if rows else None,
            "projection_source": dict(Counter(r.get("projection_source") for r in rows)),
            "error_px_p50": round(pct(errors, .5), 2) if pct(errors, .5) is not None else None,
            "error_px_p95": round(pct(errors, .95), 2) if pct(errors, .95) is not None else None,
            "ms_p50": round(pct(latencies, .5), 2) if pct(latencies, .5) is not None else None,
            "ms_p95": round(pct(latencies, .95), 2) if pct(latencies, .95) is not None else None,
            "note": "只读采样：未看见也可能是画面无角色/切图/过场，需结合截图判断"}


def watch(seconds=30, shots=0, jsonl=None):
    end, last_shot = time.perf_counter()+seconds, 0.
    rows = []
    while time.perf_counter() < end:
        code, body, _ = call("GET", "/perception")
        result = json.loads(body)
        state = result.get("self") or {}
        attack = result.get("attack") or {}
        row = {"code": code, "frame": result.get("frame_id"), "self": bool(state),
               "identity": state.get("identity"), "position": state.get("position"),
               "evidence": state.get("evidence"), "reason": state.get("reason"),
               "seen": state.get("seen"), "feet": state.get("feet_screen"),
               "error_screen": state.get("error_screen"),
               "last_seen_ts": state.get("last_seen_ts"), "last_strong_ts": state.get("last_strong_ts"),
               "mobs": len(result.get("mobs", [])), "in_range": attack.get("in_range"),
               "fps": result.get("fps"), "ms": result.get("processing_ms"),
               "stale": result.get("stale"), "error": result.get("error"),
               "projection_source": result.get("projection_source"),
               "error_world": attack.get("error_world"),
               # 诊断：门控、候选簇、背景位移与估计误差分量；平台/小地图质量用于核对遮挡期的定位
               "diag": state.get("diag"), "platform": (result.get("pose") or {}).get("platform"),
               "minimap": (result.get("pose") or {}).get("minimap")}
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
