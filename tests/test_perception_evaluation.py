"""人工标签评估的分母、类别与重复匹配边界。"""

import copy
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
import pytest


def evaluator():
    try:
        return importlib.import_module("scripts.evaluate_perception")
    except ModuleNotFoundError:
        pytest.fail("缺少离线感知评估脚本")


def config(**perception):
    """回放用的最小配置：沿用真实 default.yaml 的感知段（含 self_tracking 全部键）。"""
    from src.common.config import load_config
    values = copy.deepcopy(load_config()["perception"])
    values.update(perception)
    return {"bot": {"map_id": "103010000"}, "perception": values}


def prediction(file="standing/00000.png", detections=(), feet=None, found=False, elapsed=10):
    return {"file": file, "scene": file.split("/")[0],
            "self": {"position": "visual" if found else "unusable",
                      "seen": bool(found), "feet_screen": feet},
            "detections": list(detections), "processing_ms": elapsed}


def mob(kind, box, score=1):
    return {"mob_id": kind, "bbox": box, "score": score}


def test_unlabelled_results_never_claim_precision_or_recall():
    rows = [prediction(found=True), prediction("jump/00000.png", elapsed=30)]
    result = evaluator().evaluate_predictions(rows)
    assert result["frames"] == 2 and result["player"]["found_ratio"] == 0.5
    assert result["scenes"]["standing"]["found_ratio"] == 1
    assert result["scenes"]["jump"]["found_ratio"] == 0
    assert result["mobs"]["status"] == "not_measured"
    assert result["mobs"]["precision"] is None and result["mobs"]["recall"] is None
    assert result["player"]["feet_error"]["status"] == "not_measured"
    assert result["cpu_ms"]["p50"] == 20 and result["cpu_ms"]["p95"] == 29


def test_matching_is_class_aware_and_duplicate_is_false_positive():
    rows = [prediction(detections=[mob("1", [0, 0, 10, 10]),
                                      mob("1", [0, 0, 10, 10], .9),
                                      mob("2", [0, 0, 10, 10])])]
    labels = {"frames": [{"file": rows[0]["file"], "mobs": [mob("1", [0, 0, 10, 10]),
                                                                       mob("3", [30, 0, 10, 10])]}]}
    m = evaluator().evaluate_predictions(rows, labels)["mobs"]
    assert (m["tp"], m["fp"], m["fn"], m["duplicates"]) == (1, 2, 1, 1)
    assert m["precision"] == pytest.approx(1 / 3) and m["recall"] == 0.5
    assert m["by_class"]["0000002"]["fp"] == 1


def test_greedy_iou_matches_best_pair_and_uses_inclusive_threshold():
    rows = [prediction(detections=[mob("1", [0, 0, 10, 10]),
                                      mob("1", [1, 0, 10, 10])])]
    labels = {"frames": [{"file": rows[0]["file"], "mobs": [mob("1", [0, 0, 10, 10]),
                                                                       mob("1", [5, 0, 10, 10])]}]}
    metrics = evaluator().evaluate_predictions(rows, labels, iou_threshold=3 / 7)["mobs"]
    assert (metrics["tp"], metrics["fp"], metrics["fn"]) == (2, 0, 0)


def test_unlabelled_frames_are_excluded_from_labelled_denominators():
    rows = [prediction(detections=[mob("1", [0, 0, 10, 10])]),
            prediction("jump/00000.png", [mob("2", [0, 0, 10, 10])])]
    labels = {"frames": [{"file": rows[0]["file"], "mobs": [mob("1", [0, 0, 10, 10])]}]}
    metrics = evaluator().evaluate_predictions(rows, labels)["mobs"]
    assert metrics["labelled_frames"] == 1 and metrics["precision"] == 1 and metrics["recall"] == 1


def test_explicit_empty_mob_annotation_counts_false_positives():
    rows = [prediction(detections=[mob("1", [0, 0, 10, 10])])]
    metrics = evaluator().evaluate_predictions(rows, {"frames": [{"file": rows[0]["file"], "mobs": []}]})["mobs"]
    assert metrics["status"] == "measured" and metrics["fp"] == 1
    assert metrics["precision"] == 0 and metrics["recall"] is None


def test_player_error_has_labeled_misses_and_literal_distance():
    rows = [prediction(feet=[13, 14], found=True), prediction("jump/00000.png")]
    labels = {"frames": [{"file": row["file"], "player_feet": [10, 10]} for row in rows]}
    e = evaluator().evaluate_predictions(rows, labels)["player"]["feet_error"]
    assert e["samples"] == 1 and e["missed"] == 1 and e["mean_px"] == 5 and e["max_px"] == 5


def test_ui_violation_requires_positive_area_not_boundary_touch():
    rows = [prediction(detections=[mob("1", [10, 0, 5, 5]), mob("2", [9, 0, 5, 5]),
                                      mob("3", [1, 1, 2, 2])])]
    assert evaluator().evaluate_predictions(rows, exclude=[[0, 0, 10, 10]])["mobs"]["ui_violations"] == 2


@pytest.mark.parametrize("bad", [[0, 0, -1, 2], [0, 0, 1], [0, 0, float("nan"), 2]])
def test_invalid_label_boxes_are_rejected(bad):
    rows = [prediction()]
    with pytest.raises(ValueError):
        evaluator().evaluate_predictions(rows, {"frames": [{"file": rows[0]["file"], "mobs": [mob("1", bad)]}]})


def test_unknown_or_duplicate_label_file_does_not_silently_disappear():
    row = prediction()
    for labels in ({"frames": [{"file": "missing.png", "mobs": []}]},
                   {"frames": [{"file": row["file"], "mobs": []}] * 2}):
        with pytest.raises(ValueError):
            evaluator().evaluate_predictions([row], labels)


def test_empty_dataset_has_no_fabricated_rates():
    r = evaluator().evaluate_predictions([])
    assert r["frames"] == 0 and r["player"]["found_ratio"] is None
    assert r["cpu_ms"]["p50"] is None and r["cpu_ms"]["p95"] is None


def test_replay_recurses_indexes_and_uses_real_detectors(tmp_path):
    image = np.full((80, 120, 3), 35, np.uint8)
    for scene in ("standing", "jump"):
        directory = tmp_path / scene / "take"
        directory.mkdir(parents=True)
        cv2.imwrite(str(directory / "00000.png"), image)
        (directory / "index.jsonl").write_text(json.dumps({"file": "00000.png", "scene": scene,
            "timestamp": 2, "facing": "left", "pose": {"ok": False}}) + "\n", encoding="utf-8")
    result = evaluator().run_dataset(tmp_path, cfg=config(), template_root=tmp_path / "absent", mob_ids=[])
    assert result["frames"] == 2 and set(result["scenes"]) == {"standing", "jump"}
    assert result["mobs"]["status"] == "not_measured" and result["player"]["found"] == 0


def test_replay_accepts_dataset_relative_label_path(tmp_path):
    directory = tmp_path / "scene"
    directory.mkdir()
    cv2.imwrite(str(directory / "0.png"), np.full((30, 40, 3), 35, np.uint8))
    (directory / "index.jsonl").write_text('{"file":"0.png","timestamp":1,"pose":{"ok":false}}\n', encoding="utf-8")
    labels = {"frames": [{"file": "scene/0.png", "mobs": []}]}
    result = evaluator().run_dataset(tmp_path, labels=labels, cfg=config(),
                                     template_root=tmp_path / "absent", mob_ids=[])
    assert result["mobs"]["status"] == "measured" and result["mobs"]["labelled_frames"] == 1
    assert set(result["scenes"]) == {"scene"}


def test_cli_writes_json_and_accepts_repo_relative_labels(tmp_path):
    directory = tmp_path / "standing"
    directory.mkdir()
    cv2.imwrite(str(directory / "0.png"), np.full((80, 120, 3), 35, np.uint8))
    (directory / "index.jsonl").write_text('{"file":"0.png","scene":"standing","timestamp":1,"pose":{"ok":false}}\n', encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    labels_file = tmp_path / "labels.json"
    labels_file.write_text(json.dumps({"frames": [{"file": os.path.relpath(directory / "0.png", root),
                                                   "mobs": []}]}), encoding="utf-8")
    output = tmp_path / "report" / "evaluation.json"
    completed = subprocess.run([sys.executable, str(root / "scripts/evaluate_perception.py"),
                                "--dataset", str(tmp_path), "--labels", str(labels_file), "--out", str(output)],
                               cwd=root, env={**os.environ, "PYTHONUTF8": "1"}, text=True,
                               capture_output=True, encoding="utf-8", check=True)
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["frames"] == 1 and saved["mobs"]["status"] == "measured"
    assert saved["predictions"][0]["file"] == "standing/0.png"
    assert json.loads(completed.stdout)["mobs"]["labelled_frames"] == 1


def test_replay_rejects_pose_timestamp_from_another_frame(tmp_path):
    cv2.imwrite(str(tmp_path / "0.png"), np.full((30, 40, 3), 35, np.uint8))
    (tmp_path / "index.jsonl").write_text('{"file":"0.png","timestamp":2,"pose":{"timestamp":1,"ok":true,"x":0,"feet_y":0}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="同一帧"):
        evaluator().run_dataset(tmp_path, cfg=config(), template_root=tmp_path / "absent", mob_ids=[])
