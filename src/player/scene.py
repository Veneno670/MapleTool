"""背景位移（镜头移动）测量（06A §7.2）。

**相对参考画面测量，而不是逐帧累加**：参考画面上取一次特征点，之后每帧直接测“当前帧相对
参考画面”的位移。镜头静止时误差因此不随时间增长；只有换参考（位移太大或特征点快丢光）时，
旧参考的总位移和残差才并入偏置与误差。

测不出来就是测不出来：返回 ``ok=False``，调用方不得把它当成零位移。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class SceneShift:
    ok: bool
    dx: float = 0.
    dy: float = 0.
    residual: float = 0.        # 本帧测量残差（屏幕像素，内点偏离中位位移的 p90）
    chain_error: float = 0.     # 历次换参考累计的误差（屏幕像素）
    inlier_ratio: float = 0.
    features: int = 0
    rebased: bool = False
    reason: str = ''

    def brief(self) -> dict:
        return {'ok': self.ok, 'dx': round(self.dx, 2), 'dy': round(self.dy, 2),
                'residual': round(self.residual, 3), 'chain_error': round(self.chain_error, 3),
                'inlier_ratio': round(self.inlier_ratio, 3), 'features': self.features,
                'rebased': self.rebased, 'reason': self.reason}


def exclusion_mask(shape, rects=(), feet=None, self_size=None) -> np.ndarray:
    """背景测量用的有效区域掩码（255 = 可用）：去掉界面、小地图、自己脚底附近和怪物框。"""
    h, w = shape[:2]
    mask = np.full((h, w), 255, np.uint8)
    for rect in rects:
        x, y, rw, rh = (int(round(v)) for v in rect)
        mask[max(0, y):max(0, y+rh), max(0, x):max(0, x+rw)] = 0
    if feet is not None and self_size is not None:
        sw, sh = self_size
        x0, x1 = int(feet[0]-sw/2), int(feet[0]+sw/2)
        y0, y1 = int(feet[1]-sh), int(feet[1]+sh*.25)
        mask[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = 0
    return mask


class SceneTracker:
    """持有一张参考画面与其特征点；``measure`` 给出当前帧相对“最初参考”的累计位移。"""

    def __init__(self, params):
        self.p = params
        self.reset()

    def reset(self):
        self._gray = None
        self._points = None
        self._bias = np.zeros(2)       # 历次换参考累积的位移（相对最初参考）
        self._chain = 0.               # 历次换参考累积的误差
        self.last: SceneShift | None = None

    @property
    def ready(self) -> bool:
        return self._gray is not None

    def set_reference(self, gray: np.ndarray, mask: np.ndarray) -> bool:
        """以当前帧为新参考（偏置与误差清零）；特征点不足时返回 False。"""
        self.reset()
        return self._take(gray, mask)

    def _take(self, gray, mask) -> bool:
        p = self.p
        points = cv2.goodFeaturesToTrack(gray, maxCorners=int(p.scene_max_features),
                                         qualityLevel=.01, minDistance=8, mask=mask, blockSize=5)
        if points is None or len(points) < p.scene_min_features:
            self._gray = self._points = None
            return False
        self._gray, self._points = gray, points.astype(np.float32)
        return True

    def measure(self, gray: np.ndarray, mask: np.ndarray) -> SceneShift:
        result = self._measure(gray, mask)
        self.last = result
        return result

    def _measure(self, gray, mask) -> SceneShift:
        p = self.p
        if self._gray is None:
            return SceneShift(False, reason='no_reference')
        if gray.shape != self._gray.shape:
            return SceneShift(False, reason='shape_changed')
        ref = self._points
        lk = dict(winSize=(21, 21), maxLevel=3,
                  criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, .01))
        cur, status, _ = cv2.calcOpticalFlowPyrLK(self._gray, gray, ref, None, **lk)
        if cur is None:
            return SceneShift(False, reason='flow_failed')
        back, status_b, _ = cv2.calcOpticalFlowPyrLK(gray, self._gray, cur, None, **lk)
        if back is None:
            return SceneShift(False, reason='flow_failed')
        ok = (status.ravel() == 1) & (status_b.ravel() == 1)
        ok &= np.linalg.norm((back-ref).reshape(-1, 2), axis=1) <= p.scene_fb_px
        cur2 = cur.reshape(-1, 2)
        h, w = gray.shape
        inside = (cur2[:, 0] >= 0) & (cur2[:, 0] < w) & (cur2[:, 1] >= 0) & (cur2[:, 1] < h)
        ok &= inside
        # 当前帧的排除区域（移动的怪、自己）里的点不作数
        xi = np.clip(cur2[:, 0].astype(int), 0, w-1)
        yi = np.clip(cur2[:, 1].astype(int), 0, h-1)
        ok &= mask[yi, xi] > 0
        total = len(ref)
        valid = int(ok.sum())
        if valid < p.scene_min_features:
            return SceneShift(False, features=int(ok.sum()), reason='few_features')
        d = (cur2-ref.reshape(-1, 2))[ok]
        med = np.median(d, axis=0)
        dev = np.linalg.norm(d-med, axis=1)
        inl = dev <= p.scene_inlier_px
        n_in = int(inl.sum())
        # 质量看“跟上的点里有多少是同一位移”；存活率（相对参考点总数）只决定是否提前换参考
        ratio, survival = n_in/valid, n_in/total
        if n_in < p.scene_min_features:
            return SceneShift(False, features=n_in, inlier_ratio=ratio, reason='few_inliers')
        if ratio < p.scene_inlier_ratio:
            # 内点太少：多半是视差层或大面积运动物体，宁可测不出也不给错误位移
            return SceneShift(False, features=n_in, inlier_ratio=ratio, reason='low_inlier_ratio')
        pts = cur2[ok][inl]
        spread_x = (pts[:, 0].max()-pts[:, 0].min())/w
        spread_y = (pts[:, 1].max()-pts[:, 1].min())/h
        if spread_x < p.scene_spread_x or spread_y < p.scene_spread_y:
            return SceneShift(False, features=n_in, inlier_ratio=ratio, reason='low_spread')
        shift = np.median(d[inl], axis=0)
        residual = float(np.percentile(np.linalg.norm(d[inl]-shift, axis=1), 90))
        if float(np.hypot(*shift)) > p.scene_max_shift_px:
            return SceneShift(False, features=n_in, inlier_ratio=ratio, reason='shift_too_large')
        total_shift = self._bias+shift
        result = SceneShift(True, float(total_shift[0]), float(total_shift[1]), residual,
                            self._chain, ratio, n_in)
        if (float(np.hypot(*shift)) > p.scene_rebase_px
                or survival < p.scene_inlier_ratio+p.scene_rebase_inlier_margin):
            # 换参考：位移并入偏置，本次残差（至少 floor）并入链误差；之后相对新参考测量
            bias, chain = total_shift.copy(), self._chain+max(residual, p.scene_residual_floor_px)
            if self._take(gray, mask):
                self._bias, self._chain = bias, chain
                result = SceneShift(True, result.dx, result.dy, residual, chain, ratio, n_in, True)
            else:
                # 新参考取不到特征点：参考链断了，下一帧起无法测量
                self._gray = self._points = None
        return result
