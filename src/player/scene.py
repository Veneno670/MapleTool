"""背景位移测量（06A §7.2）：相对锚点参考画面直接测位移，不逐帧累加。

做法：在参考画面上取稀疏特征点，用前后向光流把“参考帧 → 当前帧”的位移估出来，并用
前后向一致性、内点比例、横纵覆盖、位移幅度四项质量门槛决定这一帧是否可用。任何一项不满足都
表示“本帧无法测量”，调用方必须把它当作不可用（不是零位移）。

排除区域：界面固定 UI、小地图、自己脚底附近的矩形、本帧怪物框——这些都会自己动或遮挡背景。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# 特征提取与光流的算法参数：只影响“能拿到多少个候选点”，
# 真正决定可不可用是配置里的 scene_* 质量门槛（06A §7.2）。
FEATURE_MAX = 220
FEATURE_QUALITY = 0.01
FEATURE_MIN_DISTANCE = 5
# 窗口 31 + 2 层金字塔：能覆盖约 40 像素的参考-当前位移（超过就换参考）。
# 窗口太小时大位移会返回“零位移”而不是失败，那才是真正的危险。
FLOW_WINDOW = (31, 31)
FLOW_LEVELS = 2
FLOW_CRITERIA = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01)
FORWARD_BACKWARD_PX = 1.0
# 光流在这套窗口/层数下可靠覆盖的位移上限（屏幕像素）；换参考阈值必须在这以内
FLOW_RELIABLE_PX = 40.0
# 任一质量门槛不满足，本帧就是“无法测量”：既不能当零位移，也不能拿来换参考
UNTRUSTWORTHY = ('spread_low', 'shift_too_large', 'no_inliers', 'flow_failed',
                 'frame_changed', 'too_few_features', 'no_reference',
                 'inlier_ratio_low', 'too_few_inliers')


@dataclass(frozen=True)
class SceneShift:
    """一帧的背景位移测量结果（屏幕像素，场景整体向右/向下为正）。"""

    ok: bool
    reason: str = ''
    dx: float = 0.0
    dy: float = 0.0
    residual: float = 0.0     # 内点偏离中位位移的第 90 百分位（像素）
    features: int = 0         # 参与估计的内点数
    inlier_ratio: float = 0.0

    def brief(self) -> dict:
        return {'ok': self.ok, 'reason': self.reason, 'dx': round(self.dx, 2),
                'dy': round(self.dy, 2), 'residual': round(self.residual, 3),
                'features': self.features, 'inlier_ratio': round(self.inlier_ratio, 3)}


class SceneTracker:
    """相对参考画面的背景位移测量器；每个视觉锚点（强/弱证据）对应一次 ``anchor()``。"""

    def __init__(self, params, exclude=()):
        self.params = params
        self.exclude = tuple(tuple(int(v) for v in box) for box in (exclude or ()))
        self.reference: np.ndarray | None = None
        self.points: np.ndarray | None = None
        self._offset = (0.0, 0.0)     # 参考链累计位移
        self._residual = 0.0          # 参考链累计残差
        self.rebases = 0

    # ---- 参考画面 ----
    def reset(self) -> None:
        self.reference = None
        self.points = None
        self._offset = (0.0, 0.0)
        self._residual = 0.0
        self.rebases = 0

    def anchor(self, frame: np.ndarray, feet_screen=None, mob_boxes=()) -> None:
        """把本帧设为参考画面，并一次性取出可跟踪的特征点。"""
        gray = self._gray(frame)
        mask = self._valid_mask(gray.shape, feet_screen, mob_boxes)
        self.reference = gray
        self.points = self._features(gray, mask)
        self._offset = (0.0, 0.0)
        self._residual = 0.0

    @property
    def has_reference(self) -> bool:
        return self.reference is not None

    @property
    def offset(self) -> tuple[float, float]:
        return self._offset

    @property
    def residual(self) -> float:
        return self._residual

    # ---- 测量 ----
    def measure(self, frame: np.ndarray, feet_screen=None, mob_boxes=()) -> SceneShift:
        """测“当前帧相对参考画面”的位移；不可用时 ``ok=False`` 且不更新累计量。"""
        if self.reference is None:
            return SceneShift(False, 'no_reference')
        gray = self._gray(frame)
        if gray.shape != self.reference.shape:
            return SceneShift(False, 'frame_changed')
        if self.points is None or len(self.points) < int(self.params.scene_min_features):
            return SceneShift(False, 'too_few_features')
        shift = self._estimate(gray)
        if shift.reason in UNTRUSTWORTHY:
            return shift
        dx = self._offset[0] + shift.dx
        dy = self._offset[1] + shift.dy
        residual = self._residual + shift.residual
        # 门槛不满足的帧一律不可用（06A §7.2），绝不用它写偏置。
        # 换参考有两种触发：累计位移超过阈值，或测量合格但内点比例已接近下限
        # （特征点快移出画面，再不换参考后面就测不出来了）。
        near_gate = (shift.inlier_ratio
                     < self.params.scene_inlier_ratio + self.params.scene_rebase_inlier_margin)
        if not near_gate and max(abs(dx), abs(dy)) <= self.params.scene_rebase_px:
            return SceneShift(True, '', dx, dy, residual, shift.features, shift.inlier_ratio)
        total = SceneShift(True, 'rebased', dx, dy, residual, shift.features,
                           shift.inlier_ratio)
        self.anchor(frame, feet_screen, mob_boxes)
        # 换参考后 _offset/_residual 归零，累计量改由偏置承载（只有这里累积误差）
        self._offset = (dx, dy)
        self._residual = residual + self.params.scene_residual_floor_px
        self.rebases += 1
        return total

    # ---- 内部 ----
    @staticmethod
    def _gray(frame: np.ndarray) -> np.ndarray:
        if frame is None or frame.ndim != 3 or frame.size == 0:
            raise ValueError('背景位移测量需要非空 BGR 画面')
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    def _valid_mask(self, shape, feet_screen, mob_boxes) -> np.ndarray:
        height, width = shape
        mask = np.full((height, width), 255, np.uint8)
        for (x, y, w, h) in self.exclude:
            mask[max(0, y):max(0, y + h), max(0, x):max(0, x + w)] = 0
        if feet_screen is not None:
            half_w, half_h = self.params.scene_self_mask[0] / 2., self.params.scene_self_mask[1]
            cx, bottom = float(feet_screen[0]), float(feet_screen[1])
            x0, x1 = int(round(cx - half_w)), int(round(cx + half_w))
            y0, y1 = int(round(bottom - half_h)), int(round(bottom))
            mask[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = 0
        for (x, y, w, h) in mob_boxes or ():
            mask[max(0, int(y)):max(0, int(y + h)), max(0, int(x)):max(0, int(x + w))] = 0
        return mask

    @staticmethod
    def _features(gray: np.ndarray, mask: np.ndarray) -> np.ndarray | None:
        points = cv2.goodFeaturesToTrack(gray, FEATURE_MAX, FEATURE_QUALITY,
                                         FEATURE_MIN_DISTANCE, mask=mask)
        if points is None:
            return None
        return points.reshape(-1, 1, 2).astype(np.float32)

    def _estimate(self, gray: np.ndarray) -> SceneShift:
        points = self.points
        forward, status, _ = cv2.calcOpticalFlowPyrLK(
            self.reference, gray, points, None, winSize=FLOW_WINDOW, maxLevel=FLOW_LEVELS,
            criteria=FLOW_CRITERIA)
        if forward is None:
            return SceneShift(False, 'flow_failed')
        backward, back_status, _ = cv2.calcOpticalFlowPyrLK(
            gray, self.reference, forward, None, winSize=FLOW_WINDOW, maxLevel=FLOW_LEVELS,
            criteria=FLOW_CRITERIA)
        if backward is None:
            return SceneShift(False, 'flow_failed')
        keep = ((status.reshape(-1) == 1) & (back_status.reshape(-1) == 1))
        if not keep.any():
            return SceneShift(False, 'no_inliers')
        source = points.reshape(-1, 2)[keep]
        target = forward.reshape(-1, 2)[keep]
        back = backward.reshape(-1, 2)[keep]
        fb_error = np.linalg.norm(back - source, axis=1)
        keep = fb_error <= FORWARD_BACKWARD_PX
        if not keep.any():
            return SceneShift(False, 'no_inliers')
        source, target = source[keep], target[keep]
        delta = target - source
        median = np.median(delta, axis=0)
        deviation = np.linalg.norm(delta - median, axis=1)
        # 内点判定不能用“自己的百分位”当阈值（那样内点比例天然固定约 90%）：
        # 用绝对容差（前后向误差量级）把视差层/前景层排除在外。
        inliers = deviation <= FORWARD_BACKWARD_PX
        if not inliers.any():
            return SceneShift(False, 'no_inliers')
        residual = float(np.percentile(deviation[inliers], 90))
        delta = delta[inliers]
        median = np.median(delta, axis=0)
        count = len(delta)
        ratio = count / float(len(points))
        height, width = gray.shape[:2]
        # 覆盖度用“内点所在位置”衡量：只靠一小块纹理估出来的位移不可信
        source = source[inliers]
        spread_x = (source[:, 0].max() - source[:, 0].min()) / max(1., width)
        spread_y = (source[:, 1].max() - source[:, 1].min()) / max(1., height)
        result = SceneShift(True, '', float(median[0]), float(median[1]), residual,
                            count, ratio)
        if count < int(self.params.scene_min_features):
            return SceneShift(False, 'too_few_inliers', result.dx, result.dy, residual, count, ratio)
        if ratio < self.params.scene_inlier_ratio:
            return SceneShift(False, 'inlier_ratio_low', result.dx, result.dy, residual, count, ratio)
        if spread_x < self.params.scene_spread_x or spread_y < self.params.scene_spread_y:
            return SceneShift(False, 'spread_low', result.dx, result.dy, residual, count, ratio)
        if max(abs(result.dx), abs(result.dy)) > self.params.scene_max_shift_px:
            return SceneShift(False, 'shift_too_large', result.dx, result.dy, residual, count, ratio)
        return result
