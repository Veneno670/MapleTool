"""只读采集同帧 PNG、Pose、按键：python scripts/experiments/collect_frames.py standing --n 40 --fps 10。"""
from __future__ import annotations
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def coherent_frame(timeout=10):
    info = json.loads((ROOT / ".runtime/bridge.json").read_text(encoding="utf-8"))
    request = Request(info["url"]+"/frame?metadata=1", headers={"X-Token": info["token"]})
    with urlopen(request, timeout=timeout) as response:
        meta = json.loads(response.headers["X-Observation"])
        return response.read(), meta


def collect(scene, n=40, fps=10, out=None):
    if n < 1 or not 0 < fps <= 30:
        raise ValueError("n 必须为正数，fps 必须在 (0,30]")
    if not scene or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in scene):
        raise ValueError("场景名称只允许字母、数字、横线和下划线")
    out = Path(out) if out else ROOT / ".runtime/datasets/m4" / scene / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=False)
    last, count, deadline = None, 0, time.perf_counter()+max(30, n/fps*5)
    with (out/"index.jsonl").open("w", encoding="utf-8") as index:
        while count < n and time.perf_counter() < deadline:
            started = time.perf_counter()
            png, meta = coherent_frame()
            identity = (meta["backend"], meta["frame_id"], meta["timestamp"])
            if identity != last:
                last = identity
                name = f"{count:05d}.png"
                (out/name).write_bytes(png)
                index.write(json.dumps({"file": name, "scene": scene, **meta}, ensure_ascii=False)+"\n")
                index.flush()
                count += 1
            time.sleep(max(0., 1/fps-(time.perf_counter()-started)))
    if count != n:
        raise RuntimeError(f"帧停止更新：只保存 {count}/{n}，目录 {out}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene")
    parser.add_argument("--n", type=int, default=40)
    parser.add_argument("--fps", type=float, default=10)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    print(collect(args.scene, args.n, args.fps, args.out))
