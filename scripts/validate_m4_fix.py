"""同一人工标注集的补做消融/耗时；不写标签、不代替实机施法验收。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cv2
import numpy as np
from src.common.config import load_config
from src.perception.mobs import MobDetector, iou
from scripts.evaluate_perception import evaluate_predictions


def strata(rows, labels):
    counts = {key: {"tp": 0, "fn": 0} for key in ("unoccluded_inside_frame", "occluded_or_clipped")}
    for row, label in zip(rows, labels["frames"]):
        pairs = sorted(((iou(d["bbox"], m["bbox"]), pi, li)
                        for pi, d in enumerate(row["detections"]) for li, m in enumerate(label["mobs"])
                        if d["mob_id"] == m["mob_id"] and iou(d["bbox"], m["bbox"]) >= .5), reverse=True)
        used_p, used_l = set(), set()
        for _, pi, li in pairs:
            if pi not in used_p and li not in used_l:
                used_p.add(pi)
                used_l.add(li)
        for li, mob in enumerate(label["mobs"]):
            x, y, w, h = mob["bbox"]
            clipped = x < 0 or y < 0 or x+w > row["width"] or y+h > row["height"]
            key = "occluded_or_clipped" if mob.get("occluded") or clipped else "unoccluded_inside_frame"
            counts[key]["tp" if li in used_l else "fn"] += 1
    for values in counts.values():
        values["recall"] = values["tp"] / (values["tp"] + values["fn"])
    return counts


def run(labels_path, out):
    raw = Path(labels_path).read_bytes()
    labels = json.loads(raw)
    frames = [(label, cv2.imdecode(np.fromfile(ROOT/label["file"], dtype=np.uint8), cv2.IMREAD_COLOR))
              for label in labels["frames"]]
    cfg = load_config()["perception"]
    cv2.setNumThreads(cfg["opencv_threads"])
    common = {**deepcopy(cfg["mobs"]), "exclude": cfg["exclude"]}
    variants = {
        "baseline": {**common, "proposal_mode": "pyramid", "nms_iou": .35},
        "parts_no_mushroom_grid": {**common, "part_grid_by_id": {}, "nms_iou": .35},
        "parts_with_grid": {**common, "nms_iou": .35},
        "final": common,
    }
    results = {}
    for name, variant in variants.items():
        detector = MobDetector(ROOT/"data/templates/mobs", ["0130100", "0100101", "1210102", "1110100", "1120100"], variant)
        rows = []
        # 一帧预热不计时，各版随后都按同一顺序处理60帧。
        detector.detect(frames[0][1], 0)
        for label, frame in frames:
            start = time.perf_counter()
            found = detector.detect(frame, 0)
            elapsed = (time.perf_counter()-start)*1000
            if detector.last_error:
                raise RuntimeError(detector.last_error)
            rows.append({"file": label["file"], "width": frame.shape[1], "height": frame.shape[0],
                         "player": {"found": False}, "processing_ms": elapsed,
                         "detections": [{"mob_id": d.mob_id, "bbox": d.bbox, "score": d.score,
                                         "action": d.action} for d in found]})
        metrics = evaluate_predictions(rows, labels, exclude=cfg["exclude"])
        results[name] = {"mobs": metrics["mobs"], "mobs_ms": metrics["cpu_ms"],
                         "strata": strata(rows, labels), "predictions": rows}
        print(name, json.dumps({k: v for k, v in results[name].items() if k != "predictions"}), flush=True)
    digest = hashlib.sha256(raw).hexdigest()
    if hashlib.sha256(Path(labels_path).read_bytes()).hexdigest() != digest:
        raise RuntimeError("标签文件变化")
    result = {"labels_sha256": digest, "labelled_frames": len(frames), "variants": results,
              "timing_note": "One OpenCV thread; same preloaded 60 images/order, warmup excluded; algorithms wall time, no IO/init."}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, default=ROOT/".runtime/m4-work/mob-labels.json")
    parser.add_argument("--out", type=Path, default=ROOT/".runtime/m4-work/m4-fix-comparison.json")
    args = parser.parse_args()
    run(args.labels, args.out)
