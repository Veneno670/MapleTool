import json
from pathlib import Path

import numpy as np
import pytest

from src.common.config import load_config
from src.perception.mob_yolo import YoloMobDetector, build_mob_detector
from src.perception.mobs import MobDetector

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "data" / "templates" / "mobs"
MOB = "5120001"


def mobs_cfg(**yolo):
    perception = load_config()["perception"]
    return {**perception["mobs"], "exclude": perception.get("exclude", []),
            "yolo": {**perception["mobs"].get("yolo", {}), **yolo}}


class FakeBoxes:
    def __init__(self, rows):
        self.data = _Tensor(np.asarray(rows, np.float32).reshape(-1, 6))

    def __len__(self):
        return len(self.data.array)


class _Tensor:
    def __init__(self, array):
        self.array = array

    def __getitem__(self, item):
        return _Tensor(self.array[item])

    def cpu(self):
        return self

    def numpy(self):
        return self.array


class FakeModel:
    """按调用顺序返回预设框：[x1, y1, x2, y2, conf, cls]。"""

    def __init__(self, rows=()):
        self.rows = list(rows)

    def predict(self, frame, **_):
        return [type("R", (), {"boxes": FakeBoxes(self.rows)})()]


def model_dir(tmp_path, **meta):
    (tmp_path / "meta.json").write_text(json.dumps({"weights": "model.pt", "imgsz": 800,
                                                    "mob_classes": {"0": MOB}, "death_classes": {"2": MOB},
                                                    **meta}), encoding="utf-8")
    return tmp_path


def paste(frame, detector, action, x, y):
    """把某动作的第一帧模板按透明掩码贴到画面上，返回它的 XYWH。"""
    template = detector.templates._animation_templates[(MOB, action)][0]
    h, w = template.gray.shape
    roi = frame[y:y + h, x:x + w]
    roi[template.mask > 0] = template.bgr[template.mask > 0]
    return x, y, w, h


def test_yolo_is_the_default_backend():
    assert mobs_cfg()["backend"] == "yolo"


def test_template_backend_uses_template_matching():
    assert isinstance(build_mob_detector(TEMPLATES, [MOB], {**mobs_cfg(), "backend": "template"}, "200010111"), MobDetector)


def test_map_without_weights_quietly_uses_template_matching():
    """YOLO 是默认值、大多数地图没有权重：直接用模板匹配，不在界面上提示。"""
    detector = build_mob_detector(TEMPLATES, [MOB], {**mobs_cfg(), "backend": "yolo"}, "999999999")
    assert isinstance(detector, MobDetector)
    assert not any("YOLO" in w for w in detector.asset_warnings)


def test_broken_weights_fall_back_to_template_with_warning(tmp_path):
    (tmp_path / "999999999").mkdir()
    (tmp_path / "999999999" / "meta.json").write_text(json.dumps({"weights": "model.pt"}), encoding="utf-8")
    cfg = {**mobs_cfg(), "backend": "yolo", "yolo": {**mobs_cfg()["yolo"], "models_dir": str(tmp_path)}}
    detector = build_mob_detector(TEMPLATES, [MOB], cfg, "999999999")
    assert isinstance(detector, MobDetector)
    assert any("YOLO 加载失败" in w for w in detector.asset_warnings)


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError):
        build_mob_detector(TEMPLATES, [MOB], {**mobs_cfg(), "backend": "magic"}, "200010111")


def test_boxes_become_detections_with_feet_anchor_and_ignored_classes(tmp_path):
    model = FakeModel([[600, 300, 655, 357, .9, 0],      # 怪
                       [800, 300, 850, 370, .8, 1],      # 主角色：不当成怪
                       [10, 700, 60, 750, .9, 0]])       # 落在底部状态栏：丢弃
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(), model_dir(tmp_path), model=model)
    frame = np.full((768, 1366, 3), (150, 60, 25), np.uint8)
    out = detector.detect(frame, 3.)
    assert len(out) == 1 and detector.last_error == ""
    d = out[0]
    assert d.mob_id == MOB and d.action == "stand" and d.ts == 3.
    assert d.bbox == (600., 300., 55., 57.) and d.anchor == (627.5, 357.)


def test_death_is_judged_by_die_templates_inside_the_box(tmp_path):
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(), model_dir(tmp_path), model=FakeModel())
    frame = np.full((768, 1366, 3), (150, 60, 25), np.uint8)
    dying = paste(frame, detector, "die1", 300, 300)
    alive = paste(frame, detector, "stand", 700, 300)
    detector.model = FakeModel([[x, y, x + w, y + h, .9, 0] for x, y, w, h in (dying, alive)])
    actions = {round(d.bbox[0]): d.action for d in detector.detect(frame, 0.)}
    assert actions == {300: "die1", 700: "stand"}


def test_death_class_from_model_when_configured(tmp_path):
    model = FakeModel([[600, 300, 655, 357, .9, 2], [800, 300, 855, 357, .9, 0]])
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(death="model"), model_dir(tmp_path), model=model)
    actions = sorted(d.action for d in detector.detect(np.zeros((768, 1366, 3), np.uint8), 0.))
    assert actions == ["die1", "stand"]


def test_auto_death_follows_the_weights_metadata(tmp_path):
    model = FakeModel([[600, 300, 655, 357, .9, 2]])
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(death="auto"), model_dir(tmp_path, death="model"), model=model)
    assert detector.death == "model"
    assert [d.action for d in detector.detect(np.zeros((768, 1366, 3), np.uint8), 0.)] == ["die1"]


def test_death_class_is_dropped_when_death_is_judged_by_templates(tmp_path):
    model = FakeModel([[600, 300, 655, 357, .9, 2]])
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(), model_dir(tmp_path), model=model)
    assert detector.detect(np.zeros((768, 1366, 3), np.uint8), 0.) == []


def test_prediction_error_is_reported_not_raised(tmp_path):
    class Broken(FakeModel):
        def predict(self, frame, **_):
            raise RuntimeError("显卡掉线")
    detector = YoloMobDetector(TEMPLATES, [MOB], mobs_cfg(), model_dir(tmp_path), model=Broken())
    assert detector.detect(np.zeros((768, 1366, 3), np.uint8), 0.) == []
    assert "显卡掉线" in detector.last_error


def test_shipped_200010111_model_metadata_is_consistent():
    meta = json.loads((ROOT / "data/models/mobs/200010111/meta.json").read_text(encoding="utf-8"))
    assert (ROOT / "data/models/mobs/200010111" / meta["weights"]).exists()
    assert set(meta["mob_classes"].values()) == {MOB}
