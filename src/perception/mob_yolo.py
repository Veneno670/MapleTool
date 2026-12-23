"""怪物识别的 YOLO 后端（perception.mobs.backend: yolo，2026-11-17 起默认；template 只用模板匹配）。

YOLO 负责找怪：半透明淡入、被柱子/树挡住的怪也认得出，落脚点与模板匹配一致（1205 张实机图 |dx|、|dy| p90≈2px）。
死亡默认仍由模板判：在每个 YOLO 框里只用该怪的 die 帧做原尺度精检（MobDetector._refine）。
2026-11-16 离线：模板判死的 466 个框判对 456 个，活怪误判为死亡≈0，每框约 1.2ms。
权重按地图放在 data/models/mobs/<地图编号>/：model.pt + meta.json（类别 → 怪物编号）。
没有该地图的权重时 build_mob_detector 直接用模板匹配（正常情况，只记日志）；缺 ultralytics 或加载失败时退回模板匹配并给出提示。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

from src.perception.mobs import MobDetection, MobDetector

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
MODELS_DIR = ROOT / "data" / "models" / "mobs"
LIVE_ACTION = "stand"     # YOLO 不分站立/移动；下游只关心是否以 hit/die 开头
DEATH_ACTION = "die1"


def _overlaps(box, regions) -> bool:
    x, y, w, h = box
    return any(x < ex + ew and ex < x + w and y < ey + eh and ey < y + h for ex, ey, ew, eh in regions)


def _device(requested: str) -> str:
    import torch
    requested = str(requested or "auto").lower()
    if requested == "auto":
        if torch.cuda.is_available():
            return "cuda:0"
        if getattr(torch, "xpu", None) is not None and torch.xpu.is_available():
            return "xpu"
        return "cpu"
    if requested.startswith("cuda") and not torch.cuda.is_available():
        raise RuntimeError("配置为 cuda，但本机没有可用的英伟达显卡")
    if requested.startswith("xpu") and not (getattr(torch, "xpu", None) is not None and torch.xpu.is_available()):
        raise RuntimeError("配置为 xpu，但本机没有可用的 Intel 显卡")
    return requested


class YoloMobDetector:
    """与 MobDetector 同接口：detect(frame, ts) -> list[MobDetection]，以及 last_ms/last_error/asset_warnings。"""

    _models: dict[tuple[str, str], object] = {}
    _lock = threading.Lock()

    def __init__(self, template_root: Path, mob_ids: Iterable[str], cfg: dict, model_dir: Path, *, model=None):
        self.cfg = dict(cfg)
        ycfg = dict(self.cfg.get("yolo") or {})
        meta = json.loads((Path(model_dir) / "meta.json").read_text(encoding="utf-8"))
        self.meta = meta
        self.weights = Path(model_dir) / str(meta.get("weights", "model.pt"))
        self.mob_classes = {int(k): str(v) for k, v in (meta.get("mob_classes") or {}).items()}
        self.death_classes = {int(k): str(v) for k, v in (meta.get("death_classes") or {}).items()}
        if not self.mob_classes:
            raise ValueError(f"{model_dir}/meta.json 没有 mob_classes")
        self.imgsz = int(ycfg.get("imgsz") or meta.get("imgsz") or 800)
        self.conf = float(ycfg.get("conf", .5))
        self.death_conf = float(ycfg.get("death_conf", min(self.conf, .35)))
        self.iou = float(ycfg.get("iou", .5))
        # auto：听权重 meta.json 的 death（死亡类在实机上可不可靠只有训练那版知道），没写就用模板判死
        self.death = str(ycfg.get("death", "auto"))
        if self.death == "auto":
            self.death = str(meta.get("death", "template"))
        if self.death not in ("template", "model"):
            raise ValueError("perception.mobs.yolo.death 只能是 auto、template 或 model")
        if self.death == "model" and not self.death_classes:
            raise ValueError("death: model 需要权重的 meta.json 里有 death_classes")
        self.die_threshold = float(ycfg.get("die_threshold", .9))
        self.die_pad = int(ycfg.get("die_pad_px", 8))
        self.exclude = [tuple(map(float, r)) for r in self.cfg.get("exclude", [])]
        self.last_ms = 0.
        self.last_error = ""
        self.asset_warnings: list[str] = []
        self.accelerator = "cpu"

        wanted = {str(i) for i in mob_ids}
        missing = sorted(set(self.mob_classes.values()) - wanted) if wanted else []
        if missing:
            self.asset_warnings.append(f"YOLO 权重里的怪物 {', '.join(missing)} 不在当前地图的怪物列表里")
        # 模板只用来判死和提供攻击重叠面积；不建整帧颜色索引（proposal_mode 置空）
        self.templates = MobDetector(Path(template_root), sorted(set(self.mob_classes.values())),
                                     {**self.cfg, "proposal_mode": None, "accelerator": "cpu"})
        self.asset_warnings += list(self.templates.asset_warnings)
        self._die = {}
        for (mob_id, action), frames in self.templates._animation_templates.items():
            if action.startswith("die"):
                self._die.setdefault(mob_id, []).extend(frames)
        if self.death == "template":
            for mob_id in set(self.mob_classes.values()):
                if not self._die.get(mob_id):
                    self.asset_warnings.append(f"{mob_id} 没有死亡模板，YOLO 识别不会判死（只能靠血条）")

        if model is not None:            # 测试注入
            self.model, self.device = model, "cpu"
        else:
            self.model, self.device = self._load(str(ycfg.get("device", "auto")))
        self.accelerator = self.device
        self._warm_up()

    @property
    def attack_overlap_area(self):
        return self.templates.attack_overlap_area

    def _load(self, requested):
        application_cv_threads = cv2.getNumThreads()
        import torch
        from ultralytics import YOLO
        cv2.setNumThreads(application_cv_threads)      # ultralytics 导入时会关掉 OpenCV 多线程
        device = _device(requested)
        if device.startswith("xpu"):
            # torchvision 在 XPU 上没有 NMS 内核，换成 CPU 版（测谎 YOLO 同款，17→9ms）
            from src.anticheat.tracker.yolo_tracker import _install_cpu_nms_for_xpu
            _install_cpu_nms_for_xpu()
        elif device == "cpu":
            torch.set_num_threads(max(1, min(4, os.cpu_count() or 4)))
        key = (str(self.weights.resolve()), device)
        with self._lock:
            model = self._models.get(key)
            if model is None:
                model = YOLO(str(self.weights))
                self._models[key] = model
        return model, device

    def _warm_up(self):
        """首次推理含权重融合与内存分配；放到加载时，用一张贴了怪物站立帧的蓝底图，让 NMS 等后处理也走一遍。"""
        frame = np.full((768, 1366, 3), (150, 60, 25), np.uint8)
        for frames in self.templates._animation_templates.values():
            t = frames[0]
            if t.action.startswith("stand"):
                h, w = t.gray.shape
                roi = frame[400:400 + h, 600:600 + w]
                roi[t.mask > 0] = t.bgr[t.mask > 0]
                break
        try:
            self.detect(frame, 0.)
        except Exception as exc:          # 预热失败不阻止启动，第一帧再报
            log.warning("怪物 YOLO 预热失败：%s", exc)
        self.last_error = ""

    def _predict(self, frame):
        query_conf = (min(self.conf, self.death_conf)
                      if self.death == "model" and self.death_classes else self.conf)
        result = self.model.predict(frame, imgsz=self.imgsz, conf=query_conf, iou=self.iou,
                                    device=self.device, verbose=False)[0]
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return np.zeros((0, 6), np.float32)
        return boxes.data[:, :6].cpu().numpy().astype(np.float32)

    def _is_dying(self, frame, gray, mob_id, box) -> bool:
        x, y, w, h = box
        H, W = gray.shape
        bounds = (max(0, int(x) - self.die_pad), max(0, int(y) - self.die_pad),
                  min(W, int(x + w) + self.die_pad), min(H, int(y + h) + self.die_pad))
        return any(self.templates._refine(frame, gray, t, bounds, [], self.die_threshold, 0.) is not None
                   for t in self._die.get(mob_id, ()))

    def detect(self, frame, ts: float) -> list[MobDetection]:
        started = time.perf_counter()
        self.last_error = ""
        try:
            if frame is None or frame.ndim != 3 or frame.dtype != np.uint8:
                raise ValueError("frame 必须为 uint8 BGR 图")
            frame = frame[:, :, :3]
            rows = self._predict(frame)
            gray = None
            out = []
            for x1, y1, x2, y2, score, cls in rows:
                cls = int(cls)
                score_f = float(score)
                dead_by_model = cls in self.death_classes and self.death == "model"
                if dead_by_model:
                    if score_f < self.death_conf:
                        continue
                    mob_id = self.death_classes.get(cls)
                else:
                    if score_f < self.conf:
                        continue
                    mob_id = self.mob_classes.get(cls)
                if mob_id is None:        # 主角色、死亡类（判死用模板时）等不当成怪
                    continue
                box = (float(x1), float(y1), float(x2 - x1), float(y2 - y1))
                if _overlaps(box, self.exclude):
                    continue
                if dead_by_model:
                    action = DEATH_ACTION
                elif self.death == "template":
                    if gray is None:
                        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    action = DEATH_ACTION if self._is_dying(frame, gray, mob_id, box) else LIVE_ACTION
                else:
                    action = LIVE_ACTION
                out.append(MobDetection(mob_id, box, float(score), action, float(ts),
                                        (box[0] + box[2] / 2, box[1] + box[3])))
            return _suppress_cross_class_dups(out)
        except Exception as exc:
            self.last_error = f"YOLO 怪物识别出错：{exc}"
            return []
        finally:
            self.last_ms = (time.perf_counter() - started) * 1000


def _box_iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix1, iy1 = max(ax, bx), max(ay, by)
    ix2, iy2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0.0 else 0.0


def _suppress_cross_class_dups(detections: list[MobDetection], iou_thr: float = 0.75) -> list[MobDetection]:
    """跨类别高重叠去重（2026-12-20 P13 实测：冰冻中火焰猎犬偶发同时框出 8140500 + 7130001 双叠框）。
    只合并不同种类、同生死态且 IoU >= iou_thr 的几乎同框误检，保留置信度更高的框。
    """
    if len(detections) <= 1:
        return detections
    ordered = sorted(detections, key=lambda d: d.score, reverse=True)
    kept: list[MobDetection] = []
    for cand in ordered:
        c_dead = cand.action == DEATH_ACTION
        dup = any(
            k.mob_id != cand.mob_id
            and (k.action == DEATH_ACTION) == c_dead
            and _box_iou(k.bbox, cand.bbox) >= iou_thr
            for k in kept
        )
        if not dup:
            kept.append(cand)
    return kept


def mob_backend(detector) -> str | None:
    """运行中的怪物识别器实际是哪种（界面「当前实际状态」用）：yolo / template / None（未载入）。"""
    if detector is None:
        return None
    return "yolo" if isinstance(detector, YoloMobDetector) else "template"


def model_dir_for(map_id, cfg: dict) -> Path:
    base = (cfg.get("yolo") or {}).get("models_dir")
    base = Path(base) if base else MODELS_DIR
    if not base.is_absolute():
        base = ROOT / base
    return base / str(map_id)


def build_mob_detector(template_root: Path, mob_ids, cfg: dict, map_id=""):
    """按 perception.mobs.backend 建怪物识别器：template（默认）或 yolo。
    yolo 不可用时退回模板匹配，原因写进 asset_warnings（界面显示），不阻止启动。"""
    backend = str(cfg.get("backend", "template")).lower()
    if backend not in ("template", "yolo"):
        raise ValueError(f"perception.mobs.backend 只能是 template 或 yolo，当前为 {backend}")
    if backend == "yolo":
        directory = model_dir_for(map_id, cfg)
        if not (directory / "meta.json").exists():
            # YOLO 是默认值，大多数地图还没有权重，这是正常情况：只记日志不提示（界面「当前实际状态」显示实际用的方式）
            log.info("地图 %s 没有怪物 YOLO 权重，用模板匹配", map_id or "（未知）")
            return MobDetector(template_root, mob_ids, cfg)
        try:
            detector = YoloMobDetector(template_root, mob_ids, cfg, directory)
            log.info("怪物识别：YOLO（%s，%s）", directory, detector.device)
            return detector
        except Exception as exc:
            log.exception("怪物 YOLO 加载失败，改用模板匹配")
            detector = MobDetector(template_root, mob_ids, cfg)
            detector.asset_warnings.append(f"怪物 YOLO 加载失败（{exc}），改用模板匹配")
            return detector
    return MobDetector(template_root, mob_ids, cfg)
