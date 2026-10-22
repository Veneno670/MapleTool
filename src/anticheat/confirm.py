"""M6 测谎通过弹窗：小游戏结束后弹出「成功通过测谎仪的测试」，不点「确认」角色无法移动且挡住人物。

弹窗几何取自客户端 prefab `Assets/Prefabs/UI/UIAntiMacroNotice.prefab`：根节点 289×152、
锚点与 pivot 居中；`LayerButton/UIButtonConfirm` 左上 (242, -125)、39×18。所以按钮中心相对弹窗中心
为 (+117, +58)，1366×768 客户区居中时在 (800, 442)。
模板 data/templates/anticheat/pass_dialog.png（283×146，实测裁剪，中心与弹窗中心重合）只用于判断弹窗是否出现
及其位置：49 段用户录像中 41 段出现，弹窗帧分数 ≥0.8，其余 2983 帧最高 0.37。
弹窗比状态机判定小游戏结束早约 0.1 秒出现，所以从 ACTIVE 结束起开始观察。

点击后若弹窗仍在，间隔 interval_s 再点，最多 clicks 次（防止没点到）；弹窗消失即完成。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

DIALOG_SIZE = (289, 152)            # UIAntiMacroNotice 根节点
CONFIRM_RECT = (242, 125, 39, 18)   # UIButtonConfirm：距弹窗左上 (x, y) 与宽高
# 弹窗中心 → 「确认」按钮中心
BUTTON_FROM_CENTER = (CONFIRM_RECT[0] + CONFIRM_RECT[2] / 2 - DIALOG_SIZE[0] / 2,
                      CONFIRM_RECT[1] + CONFIRM_RECT[3] / 2 - DIALOG_SIZE[1] / 2)


class PassDialogConfirm:
    def __init__(self, template: Path, click: Callable[[int, int], bool], cfg: dict | None = None):
        cfg = cfg or {}
        image = cv2.imdecode(np.fromfile(str(template), np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError(f"测谎通过弹窗模板无法读取：{template}")
        self.template = image
        self.click = click
        self.watch_s = float(cfg.get("confirm_watch_s", 8.0))
        self.max_clicks = int(cfg.get("confirm_clicks", 3))
        self.interval_s = float(cfg.get("confirm_interval_s", 0.35))
        self.threshold = float(cfg.get("confirm_score", 0.75))
        self._deadline = None
        self._next_click = 0.0
        self.clicks = 0
        self.seen = False
        self.last_score = 0.0

    @property
    def watching(self) -> bool:
        return self._deadline is not None

    def start(self, now: float) -> None:
        self._deadline = now + self.watch_s
        self._next_click, self.clicks, self.seen = now, 0, False

    def cancel(self) -> None:
        self._deadline = None

    def find(self, frame: np.ndarray) -> tuple[int, int] | None:
        """返回「确认」按钮中心的客户区坐标；弹窗不在时返回 None。只在客户区中部搜索。"""
        h, w = frame.shape[:2]
        th, tw = self.template.shape
        x0, y0 = max(0, w // 2 - 290), max(0, h // 2 - 190)
        x1, y1 = min(w, w // 2 + 290), min(h, h // 2 + 190)
        roi = frame[y0:y1, x0:x1]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return None
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        _, score, _, (lx, ly) = cv2.minMaxLoc(cv2.matchTemplate(gray, self.template, cv2.TM_CCOEFF_NORMED))
        self.last_score = float(score)
        if score < self.threshold:
            return None
        cx, cy = x0 + lx + tw / 2, y0 + ly + th / 2
        return int(cx + BUTTON_FROM_CENTER[0]), int(cy + BUTTON_FROM_CENTER[1])

    def tick(self, frame: np.ndarray | None, now: float) -> str | None:
        """观察中每帧调用。返回 None 表示继续观察，否则为结束原因：
        confirmed（点过且弹窗已消失）、gone（未点就消失，例如用户手动点了）、
        unconfirmed（点满次数弹窗仍在）、timeout（观察期内一直没出现）。"""
        if self._deadline is None or frame is None:
            return None
        button = self.find(frame)
        if button is None:
            if self.seen:
                return self._finish("confirmed" if self.clicks else "gone")
            return self._finish("timeout") if now >= self._deadline else None
        self.seen = True
        if now < self._next_click:
            return None
        if self.clicks >= self.max_clicks:
            return self._finish("unconfirmed")
        if self.click(*button):
            self.clicks += 1
            log.warning("[M6] 点击测谎通过弹窗「确认」第 %d 次 @ %s", self.clicks, button)
        self._next_click = now + self.interval_s
        return None

    def _finish(self, result: str) -> str:
        self._deadline = None
        return result
