"""离线回放 collect_frames 数据；未标注的精度/召回明确为 not_measured。

python scripts/evaluate_perception.py --dataset .runtime/datasets/m4 --labels labels.json --out evaluation.json
标签格式：{"frames":[{"file":"scene/take/00000.png","player_feet":[x,y],
"mobs":[{"mob_id":"0130100","bbox":[x,y,w,h]}]}]}。
省略 mobs 表示该帧未标注怪物；mobs=[] 明确表示人工确认没有怪物。
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from src.common.config import load_config
from src.perception.mobs import MobDetector, iou
from src.perception.projection import WorldProjection
from src.perception.tracker import MobTracker
from src.player.contract import TrackingContext
from src.player.tracker import SelfTracker
from src.minimap.tracker import MinimapResult
from src.world.localizer import Pose


def recorded_pose(pose: dict, timestamp: float) -> Pose:
    """录制里的 Pose 字典 → Pose；人物识别只认真正的 Pose 对象。没有记录的小地图质量按不可信处理。"""
    if not pose.get("ok") or pose.get("x") is None or pose.get("feet_y") is None:
        return Pose(False, str(pose.get("reason", "recorded_not_ok")), timestamp)
    mm = pose.get("minimap") or {}
    minimap = None
    if mm.get("inner_box") is not None:
        minimap = MinimapResult(True, "", tuple(mm["inner_box"]), tuple(mm.get("offset") or (0, 0)),
                                float(mm.get("score", 0.)), bool(mm.get("held", False)),
                                tuple(mm["dot"]) if mm.get("dot") else None, None, int(mm.get("area", 0)),
                                timestamp, [], float(mm.get("shape", 0.)), float(mm.get("confidence", 0.)),
                                bool(mm.get("ambiguous", False)))
    raw = pose.get("raw") or (None, None)
    step = tuple(pose["step"]) if pose.get("step") else None
    return Pose(True, "", timestamp, raw[0], raw[1], float(pose["x"]), float(pose["feet_y"]),
                pose.get("platform"), pose.get("rope"), minimap, (), step)


def _vector(values, size):
    try:
        result = tuple(float(v) for v in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("标签坐标必须为有限数值") from exc
    if len(result) != size or not all(math.isfinite(v) for v in result):
        raise ValueError("标签坐标长度/数值无效")
    if size == 4 and (result[2] <= 0 or result[3] <= 0):
        raise ValueError("标签框宽高必须为正数")
    return result


def _mob(mob):
    kind = str(mob["mob_id"])
    return {"mob_id": kind.zfill(7) if kind.isdigit() else kind,
            "bbox": _vector(mob["bbox"], 4), "score": float(mob.get("score", 0))}


def _percentiles(values):
    return {"p50": float(np.percentile(values, 50)) if values else None,
            "p95": float(np.percentile(values, 95)) if values else None}


def _found(rows):
    # 位置可用 = 直接看见自己或遮挡估计；只看 position，不自行组合其他条件（06A §10.4）
    found = sum(row["self"]["position"] in ("visual", "estimated") for row in rows)
    seen = sum(bool(row["self"]["seen"]) for row in rows)
    return {"frames": len(rows), "found": found, "seen": seen,
            "found_ratio": found / len(rows) if rows else None}


def _counts():
    return {"tp": 0, "fp": 0, "fn": 0, "duplicates": 0}


def _rates(counts):
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {**counts, "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None}


def _match(predictions, truth, threshold):
    # 按类别限制配对，再以最大 IoU 贪心；一个标签不能贡献两次 TP。
    pairs = sorted(((iou(pred["bbox"], label["bbox"]), pred["score"], pi, li)
                    for pi, pred in enumerate(predictions) for li, label in enumerate(truth)
                    if pred["mob_id"] == label["mob_id"]
                    and iou(pred["bbox"], label["bbox"]) >= threshold), reverse=True)
    used_pred, used_truth = set(), set()
    classes = defaultdict(_counts)
    for _, _, pi, li in pairs:
        if pi not in used_pred and li not in used_truth:
            used_pred.add(pi)
            used_truth.add(li)
            classes[predictions[pi]["mob_id"]]["tp"] += 1
    for pi, pred in enumerate(predictions):
        if pi not in used_pred:
            classes[pred["mob_id"]]["fp"] += 1
            if any(truth[li]["mob_id"] == pred["mob_id"]
                   and iou(pred["bbox"], truth[li]["bbox"]) >= threshold for li in used_truth):
                classes[pred["mob_id"]]["duplicates"] += 1
    for li, label in enumerate(truth):
        if li not in used_truth:
            classes[label["mob_id"]]["fn"] += 1
    return classes


def evaluate_predictions(rows, labels=None, *, exclude=(), iou_threshold=0.5):
    """纯指标函数；精确率仅统计具有显式 mobs 人工标签的帧。"""
    rows = list(rows)
    if not math.isfinite(iou_threshold) or not 0 < iou_threshold <= 1:
        raise ValueError("IoU 门限必须在 (0,1]")
    known = {row["file"] for row in rows}
    if len(known) != len(rows):
        raise ValueError("预测帧文件重复")
    annotations = {}
    for label in (labels or {}).get("frames", []):
        name = label["file"]
        if name not in known or name in annotations:
            raise ValueError(f"人工标签文件未知或重复: {name}")
        annotations[name] = label
    scene_rows = defaultdict(list)
    error_distances, missed, feet_labelled, labelled = [], 0, 0, 0
    classes = defaultdict(_counts)
    violations, detection_count = 0, 0
    for row in rows:
        scene_rows[row.get("scene", "unknown")].append(row)
        predictions = [_mob(mob) for mob in row["detections"]]
        detection_count += len(predictions)
        for pred in predictions:
            x, y, w, h = pred["bbox"]
            if any(x < ex + ew and x + w > ex and y < ey + eh and y + h > ey
                   for ex, ey, ew, eh in exclude):
                violations += 1
        annotation = annotations.get(row["file"], {})
        if annotation.get("player_feet") is not None:
            feet_labelled += 1
            expected = _vector(annotation["player_feet"], 2)
            state = row["self"]
            if state["position"] in ("visual", "estimated") and state.get("feet_screen") is not None:
                error_distances.append(math.dist(_vector(state["feet_screen"], 2), expected))
            else:
                missed += 1
        if "mobs" not in annotation:
            continue
        if not isinstance(annotation["mobs"], list):
            raise ValueError("人工 mobs 标签必须为列表，空列表表示无人/怪")
        labelled += 1
        truth = [_mob(mob) for mob in annotation["mobs"]]
        for kind, values in _match(predictions, truth, iou_threshold).items():
            for key, value in values.items():
                classes[kind][key] += value
    total = {key: sum(count[key] for count in classes.values()) for key in _counts()}
    mob_metrics = {"status": "measured" if labelled else "not_measured",
                   "labelled_frames": labelled, "iou_threshold": iou_threshold,
                   **_rates(total), "by_class": {kind: _rates(count) for kind, count in sorted(classes.items())},
                   "detections": detection_count, "ui_violations": violations}
    # 没有标签时零 TP/FP/FN 没有统计意义，避免让 0 看起来像人工验收。
    if not labelled:
        for key in ("tp", "fp", "fn", "duplicates"):
            mob_metrics[key] = None
    return {"frames": len(rows), "player": {**_found(rows), "feet_error": {
                "status": "measured" if feet_labelled else "not_measured",
                "labelled_frames": feet_labelled, "samples": len(error_distances), "missed": missed,
                "mean_px": float(np.mean(error_distances)) if error_distances else None,
                "max_px": max(error_distances) if error_distances else None,
                **{key + "_px": value for key, value in _percentiles(error_distances).items()}}},
            "scenes": {scene: _found(group) for scene, group in sorted(scene_rows.items())},
            "mobs": mob_metrics, "cpu_ms": _percentiles([float(row["processing_ms"]) for row in rows])}


def _labels_for_dataset(labels, dataset, rows):
    if labels is None:
        return None
    if isinstance(labels, (str, Path)):
        labels = json.loads(Path(labels).read_text(encoding="utf-8"))
    by_path = {(dataset / row["file"]).resolve(): row["file"] for row in rows}
    result = []
    for label in labels.get("frames", []):
        raw = Path(label["file"])
        paths = {raw.resolve()} if raw.is_absolute() else {(dataset / raw).resolve(), (ROOT / raw).resolve()}
        matches = {by_path[path] for path in paths if path in by_path}
        if len(matches) != 1:
            raise ValueError(f"标签路径未知或有歧义: {raw}")
        result.append({**label, "file": matches.pop()})
    return {"frames": result}


def run_dataset(dataset, labels=None, *, cfg=None, template_root=None, mob_ids=None, iou_threshold=0.5):
    """按录制目录重置 tracker；仅从 PNG/index 元数据重建同帧投影。"""
    dataset = Path(dataset).resolve()
    if not dataset.is_dir():
        raise ValueError(f"数据集目录不存在: {dataset}")
    cfg = load_config() if cfg is None else cfg
    pcfg = cfg.get("perception", {})
    if "opencv_threads" in pcfg:
        cv2.setNumThreads(max(1, int(pcfg["opencv_threads"])))
    template_root = Path(template_root) if template_root is not None else ROOT / "data/templates"
    if mob_ids is None:
        map_file = ROOT / "data/maps" / str(cfg["bot"]["map_id"]) / "map.json"
        map_doc = json.loads(map_file.read_text(encoding="utf-8"))
        mob_ids = sorted({str(life["id"]).zfill(7) for life in map_doc.get("life", []) if life.get("type") == "m"})
    directory = (ROOT / cfg["character"]["template_dir"] if cfg.get("character", {}).get("template_dir")
                 else Path(template_root) / "player")
    player = SelfTracker(directory, pcfg.get("self_tracking", {}),
                         float(pcfg.get("screen_to_world", 1.)), pcfg.get("exclude", []))
    mobs = MobDetector(template_root / "mobs", mob_ids,
                       {**pcfg.get("mobs", {}), "exclude": pcfg.get("exclude", [])})
    records, errors = [], []
    indexes = sorted(dataset.rglob("index.jsonl"))
    for index in indexes:
        tracker = MobTracker(pcfg.get("tracker", {}))
        previous_projection = None
        for line_no, line in enumerate(index.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            pose = row.get("pose") or {}
            timestamp = float(row.get("timestamp", pose.get("timestamp", pose.get("t", row.get("t", float("nan"))))))
            if not math.isfinite(timestamp):
                raise ValueError(f"缺少有限时间戳: {index}:{line_no}")
            for key in ("timestamp", "t"):
                if key in pose and float(pose[key]) != timestamp:
                    raise ValueError(f"Pose 必须与截图来自同一帧: {index}:{line_no}")
            image_path = (index.parent / row["file"]).resolve()
            if not image_path.is_relative_to(dataset):
                raise ValueError(f"截图路径越出数据集: {image_path}")
            pixels = cv2.imdecode(np.fromfile(image_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            if pixels is None:
                raise ValueError(f"无法读取截图: {image_path}")
            started = time.perf_counter()
            state = player.update(pixels, recorded_pose(pose, timestamp), TrackingContext("patrol", 0),
                                  timestamp, int(row.get("frame_id", 0)))
            player_ms = (time.perf_counter() - started) * 1000
            projection = None
            if state.position in ("visual", "estimated") and pose.get("ok") and pose.get("x") is not None and pose.get("feet_y") is not None:
                projection = WorldProjection(state.feet_screen, (pose["x"], pose["feet_y"]),
                                             float(pcfg.get("screen_to_world", 1)))
            projected = projection is not None
            if previous_projection is not None and previous_projection != projected:
                tracker.reset()
            previous_projection = projected
            mob_start = time.perf_counter()
            detections = mobs.detect(pixels, timestamp)
            mob_ms = (time.perf_counter() - mob_start) * 1000
            tracker_start = time.perf_counter()
            tracks = tracker.update(detections, timestamp, projection)
            tracker_ms = (time.perf_counter() - tracker_start) * 1000
            error = mobs.last_error
            if error and error not in errors:
                errors.append(error)
            relative = image_path.relative_to(dataset).as_posix()
            directories = index.parent.relative_to(dataset).parts
            scene = row.get("scene", directories[0] if directories else dataset.name)
            records.append({"file": relative, "scene": scene,
                            "timestamp": timestamp, "facing": row.get("facing", "right"),
                            "self": state.brief(),
                            "detections": [{"mob_id": d.mob_id, "bbox": list(d.bbox), "score": d.score,
                                            "action": d.action} for d in detections],
                            "tracked": [track.brief() for track in tracks],
                            "player_ms": player_ms, "mobs_ms": mob_ms, "tracker_ms": tracker_ms,
                            "processing_ms": (time.perf_counter() - started) * 1000})
    metrics = evaluate_predictions(records, _labels_for_dataset(labels, dataset, records),
                                   exclude=pcfg.get("exclude", []), iou_threshold=iou_threshold)
    metrics.update(dataset=str(dataset), recordings=len(indexes), detector_errors=errors,
                   player_template_missing=list(player.missing), predictions=records,
                   timing_note="CPU algorithms elapsed wall time; excludes image IO/template initialization")
    for key in ("player_ms", "mobs_ms", "tracker_ms"):
        metrics["cpu_ms"][key] = _percentiles([row[key] for row in records])
    return metrics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--iou", type=float, default=0.5)
    args = parser.parse_args(argv)
    result = run_dataset(args.dataset, args.labels, iou_threshold=args.iou)
    document = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(document + "\n", encoding="utf-8")
    # 屏幕摘要省略逐帧列表，完整预测保留在 --out 供人工检查/标注。
    print(json.dumps({k: v for k, v in result.items() if k != "predictions"}, ensure_ascii=False, indent=2, allow_nan=False))
    return result


if __name__ == "__main__":
    main()
