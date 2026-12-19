"""M6 测谎通过弹窗：小游戏结束后弹出「成功通过测谎仪的测试」，统一通过键盘（ESP32）发送 ESC 关闭。

模板 data/templates/anticheat/pass_dialog.png（283×146，实测裁剪）用于判断弹窗是否出现：
弹窗出现后等待偏右对数正态抽样的 confirm_esc_delay_s，发送一次 ESC；
若 confirm_esc_retry_s 后弹窗仍在画面上，最多补发第 2 次 ESC；
再经 confirm_esc_wait_s 仍未消失则判为 unconfirmed（上层立即停止巡逻并推送告警，绝不隔着模态框盲跑）。
"""
from __future__ import annotations

import logging
import random
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)


def _make_sampler(raw, name: str, rng: random.Random):
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        lo, med, hi = (float(v) for v in raw)
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        lo, hi = float(raw[0]), float(raw[1])
        med = lo + (hi - lo) * 0.42
    else:
        v = float(raw)
        return (v, v), None
    bounds = (lo, hi)
    if hasattr(rng, "gauss") and hi > lo:
        from src.input.humanize import HoldSampler
        return bounds, HoldSampler({name: (lo * 1000.0, med * 1000.0, hi * 1000.0)}, 0.5, rng)
    return bounds, None


class PassDialogConfirm:
    method = "esc"

    def __init__(self, template: Path, press_esc: Callable[[], bool] | None = None,
                 cfg: dict | None = None, rng: random.Random | None = None):
        cfg = cfg or {}
        if press_esc is None:
            raise ValueError("PassDialogConfirm 需要提供 press_esc 键盘回调")
        image = cv2.imdecode(np.fromfile(str(template), np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError(f"测谎通过弹窗模板无法读取：{template}")
        self.template = image
        self.press_esc = press_esc
        self.watch_s = float(cfg.get("confirm_watch_s", 8.0))
        self.threshold = float(cfg.get("confirm_score", 0.75))
        self.max_attempts = max(1, int(cfg.get("confirm_esc_max_attempts", 2)))
        self._rng = rng or random.Random()
        self.esc_delay, self._esc_sampler = _make_sampler(cfg.get("confirm_esc_delay_s", [0.95, 1.25, 1.85]),
                                                          "esc", self._rng)
        self.retry_delay, self._retry_sampler = _make_sampler(cfg.get("confirm_esc_retry_s", [1.2, 1.65, 2.5]),
                                                              "retry", self._rng)
        self.esc_wait_s = float(cfg.get("confirm_esc_wait_s", 2.0))
        self._deadline: float | None = None
        self._esc_at: float | None = None
        self._last_esc_at: float | None = None
        self.esc_attempts = 0
        self.esc_sent = False
        self.seen = False
        self.last_score = 0.0

    @property
    def watching(self) -> bool:
        return self._deadline is not None

    def start(self, now: float) -> None:
        self._deadline = now + self.watch_s
        self.seen = False
        self._esc_at = self._last_esc_at = None
        self.esc_attempts = 0
        self.esc_sent = False

    def cancel(self) -> None:
        self._deadline = None

    def find(self, frame: np.ndarray) -> tuple[int, int] | None:
        """返回弹窗中心客户区坐标；弹窗不在时返回 None。只在客户区中部搜索。"""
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
        return int(x0 + lx + tw / 2), int(y0 + ly + th / 2)

    def tick(self, frame: np.ndarray | None, now: float) -> str | None:
        """观察中每帧调用。返回 None 表示继续观察，否则为结束原因：
        confirmed（按过 ESC 且弹窗已消失）、gone（未按 ESC 已自行消失）、
        unconfirmed（补按重试后仍未消失）、timeout（观察期内一直没出现）。"""
        if self._deadline is None:
            return None
        if frame is None:
            if now >= self._deadline:
                return self._finish("unconfirmed" if self.seen else "timeout")
            return None
        found = self.find(frame)
        if found is None:
            if self.seen:
                return self._finish("confirmed" if self.esc_sent else "gone")
            return self._finish("timeout") if now >= self._deadline else None
        if not self.seen:
            self.seen = True
            max_close_s = (self.esc_delay[1] + max(0, self.max_attempts - 1) * self.retry_delay[1]
                           + self.esc_wait_s + 2.0)
            self._deadline = max(self._deadline, now + max_close_s)
        if self._esc_at is None:
            wait_s = (self._esc_sampler.seconds("esc", self.esc_delay[0])
                      if self._esc_sampler is not None else self._rng.uniform(*self.esc_delay))
            self._esc_at = now + wait_s
            log.warning("[M6] 测谎通过弹窗出现，%.2f 秒后按 ESC 关闭", self._esc_at - now)
            return None
        if self.esc_attempts >= self.max_attempts:
            if self._last_esc_at is not None and now - self._last_esc_at >= self.esc_wait_s:
                return self._finish("unconfirmed")
            return None
        if now < self._esc_at:
            return None
        if self.press_esc():
            self.esc_attempts += 1
            self.esc_sent = True
            self._last_esc_at = now
            if self.esc_attempts < self.max_attempts:
                retry_s = (self._retry_sampler.seconds("retry", self.retry_delay[0])
                           if self._retry_sampler is not None else self._rng.uniform(*self.retry_delay))
                self._esc_at = now + retry_s
            log.warning("[M6] 按 ESC 关闭测谎通过弹窗（第 %d/%d 次）", self.esc_attempts, self.max_attempts)
        elif now >= self._deadline:
            return self._finish("unconfirmed")
        return None

    def _finish(self, result: str) -> str:
        self._deadline = None
        return result
