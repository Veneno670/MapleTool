"""整身外观识别：名牌/勋章被遮挡时，用「帽子至名牌」的身体外观反推名牌中心。

三类证据，按可信度依次使用：
1. 静态整身模板 body.png + body_mask.png（截取角色模板时框选；左右镜像各一份）；
2. 在线外观模板：名牌清晰可见时，定期截取名牌上方身体并用 GrabCut 抠出前景，
   覆盖施法、走路等当前姿势与当前装备（不需要用户截图也能工作）；
3. 防误认（其他玩家外观可能很像）：
   - 位置门控：小地图黄点是自己的唯一身份证据。镜头跟随自己，所以自己在屏幕上的位移约等于
     小地图上的世界位移（再加镜头滞后余量）；别人与自己的相对运动不受这个约束。
     无小地图定位时退回按最大移速估计的范围；
   - 歧义放弃：相距较远的两个候选分数接近时本帧不输出；
   - 不学别人：抠出的前景同时贴住左右两边（与其他玩家重叠）时不在线学习外观。

每个模板先用整体带掩码匹配提名，再用上/中/下 × 左/右六个重叠分块在提名点附近核对，
至少 min_votes 个分块指向同一名牌中心才算命中。被地形遮住下半身时，上半身分块仍可投票。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np


@dataclass
class _BodyPart:
    name: str
    gray: np.ndarray
    mask: np.ndarray
    offset: tuple          # 分块左上角 → 名牌中心


@dataclass
class _BodyTemplate:
    name: str
    gray: np.ndarray
    mask: np.ndarray
    offset: tuple          # 模板左上角 → 名牌中心
    dynamic: bool
    ts: float = 0.0
    hue: np.ndarray | None = None
    facing: str | None = None   # 模板里角色的朝向；静态截图未知为 None
    parts: list = field(default_factory=list)


@dataclass(frozen=True)
class BodyMatch:
    center: tuple          # 名牌中心（与名牌/勋章投票同一坐标系）
    score: float
    votes: int
    template: str
    facing: str | None = None


def _hue_hist(bgr, mask):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], mask, [18, 4], [0, 180, 0, 256])
    return cv2.normalize(hist, hist, 1, 0, cv2.NORM_L1)


def foreground_mask(image, rect, iterations=4):
    """GrabCut 抠出 rect 内的角色前景；返回 rect 尺寸的 0/255 掩码。"""
    x, y, w, h = rect
    pad = 8
    H, W = image.shape[:2]
    X0, Y0, X1, Y1 = max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)
    crop = image[Y0:Y1, X0:X1]
    mask = np.zeros(crop.shape[:2], np.uint8)
    bg, fg = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    inner = (x - X0, y - Y0, w, h)
    cv2.grabCut(crop, mask, inner, bg, fg, iterations, cv2.GC_INIT_WITH_RECT)
    full = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    return full[inner[1]:inner[1] + h, inner[0]:inner[0] + w]


class BodyModel:
    def __init__(self, cfg: dict):
        self.cfg = dict(cfg)
        self.static: list[_BodyTemplate] = []
        self.dynamic: list[_BodyTemplate] = []
        self._learned_at = -math.inf
        # 名牌中心 → 在线学习区域（名牌上方身体）；静态模板存在时按其尺寸学习
        self.learn_rect = tuple(self.cfg.get("learn_rect", [-32, -86, 64, 78]))

    # ---- 模板 ----
    def load(self, directory: Path, offset) -> bool:
        directory = Path(directory)
        body, mask = directory / "body.png", directory / "body_mask.png"
        if not body.is_file() or offset is None:
            return False
        image = cv2.imdecode(np.fromfile(body, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return False
        m = cv2.imdecode(np.fromfile(mask, np.uint8), cv2.IMREAD_GRAYSCALE) if mask.is_file() else None
        if m is None or m.shape != image.shape[:2]:
            m = np.full(image.shape[:2], 255, np.uint8)
        self.add_static(image, m, offset)
        return True

    def add_static(self, image, mask, offset):
        h, w = mask.shape
        self.learn_rect = (-offset[0], -offset[1], w, h)
        for template in self._pair("body", image, mask, offset, False, 0.0):
            self.static.append(template)

    def _pair(self, name, image, mask, offset, dynamic, ts, facing=None):
        """原图 + 水平镜像：角色转身后外观左右翻转，名牌中心偏移随之镜像。"""
        w = mask.shape[1]
        flipped = (w - offset[0], offset[1])
        other = {"left": "right", "right": "left"}.get(facing)
        for side, img, m, off, face in (("R", image, mask, offset, facing),
                                        ("L", cv2.flip(image, 1), cv2.flip(mask, 1), flipped, other)):
            template = _BodyTemplate(f"{name}.{side}", cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), m,
                                     (float(off[0]), float(off[1])), dynamic, ts, _hue_hist(img, m), face)
            template.parts = self._split(template)
            yield template

    def _split(self, template):
        h, w = template.mask.shape
        min_fill = float(self.cfg.get("part_min_fill", 0.25))
        rows = ((0, int(h * .5)), (int(h * .3), int(h * .4)), (int(h * .55), h - int(h * .55)))
        cols = ((0, int(w * .6)), (int(w * .4), w - int(w * .4)))
        parts = []
        for j, (y, ph) in enumerate(rows):
            for i, (x, pw) in enumerate(cols):
                m = template.mask[y:y + ph, x:x + pw]
                gray = template.gray[y:y + ph, x:x + pw]
                if min(m.shape) < 4 or np.count_nonzero(m) < m.size * min_fill or np.std(gray[m > 0]) < 1:
                    continue
                parts.append(_BodyPart(f"{template.name}.p{j}{i}", gray, m,
                                       (template.offset[0] - x, template.offset[1] - y)))
        return parts

    @property
    def ready(self) -> bool:
        return bool(self.static or self.dynamic)

    def learn(self, frame, center, ts, facing=None) -> bool:
        """名牌清晰时调用：按间隔截取当前身体外观作为在线模板。"""
        if not self.cfg.get("learn", True) or ts - self._learned_at < float(self.cfg.get("learn_interval_s", 1.5)):
            return False
        dx, dy, w, h = self.learn_rect
        self._learned_at = ts
        x, y = int(round(center[0] + dx)), int(round(center[1] + dy))
        H, W = frame.shape[:2]
        if x < 0 or y < 0 or x + w > W or y + h > H:
            return False
        image = frame[y:y + h, x:x + w].copy()
        try:
            mask = foreground_mask(frame, (x, y, w, h))
        except cv2.error:
            return False
        fill = np.count_nonzero(mask) / mask.size
        if not 0.15 <= fill <= 0.85:
            return False
        # 前景同时大面积贴住左右两边：多半是别的玩家与自己重叠，学进去以后会把别人认成自己
        edge = max(2, w // 16)
        if (np.count_nonzero(mask[:, :edge]) > edge * h * 0.25
                and np.count_nonzero(mask[:, -edge:]) > edge * h * 0.25):
            return False
        offset = (center[0] - x, center[1] - y)
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        # 与已有在线模板几乎相同则只刷新时间，保留不同姿势的多样性
        for template in self.dynamic:
            if template.name.endswith(".R") and template.gray.shape == gray.shape:
                same = cv2.matchTemplate(gray, template.gray, cv2.TM_CCOEFF_NORMED, mask=template.mask)
                if float(np.nan_to_num(same).max()) >= float(self.cfg.get("learn_similar", 0.93)):
                    for t in self.dynamic:
                        if t.name.rsplit(".", 1)[0] == template.name.rsplit(".", 1)[0]:
                            t.ts = ts
                    return False
        index = int(ts * 1000) % 100000
        pair = list(self._pair(f"live{index}", image, mask, offset, True, ts, facing))
        if len(pair[0].parts) < int(self.cfg.get("min_votes", 2)):
            return False
        self.dynamic.extend(pair)
        limit = 2 * max(1, int(self.cfg.get("max_dynamic", 4)))
        if len(self.dynamic) > limit:
            self.dynamic.sort(key=lambda t: t.ts, reverse=True)
            del self.dynamic[limit:]
        return True

    def forget(self, ts):
        """在线模板过期（换装备、换地图光照），只保留最近 dynamic_ttl_s 内学到的。"""
        ttl = float(self.cfg.get("dynamic_ttl_s", 120))
        fresh = [t for t in self.dynamic if ts - t.ts <= ttl]
        if not fresh and self.dynamic and not self.static:
            # 长时间被遮挡、又没有静态整身模板：保留最近学到的一对，免得追踪中途失去全部外观
            latest = max(t.ts for t in self.dynamic)
            fresh = [t for t in self.dynamic if t.ts == latest]
        self.dynamic = fresh

    # ---- 识别 ----
    def detect(self, frame, gray, search, accept, strict=False) -> BodyMatch | None:
        """search=(x0, y0, x1, y1)：名牌中心可能出现的屏幕范围；
        accept(center) -> 惩罚值（0 最好）或 None（不可能是自己）：由调用方按小地图/移速门控给出。"""
        templates = self.dynamic + self.static
        if not templates:
            return None
        H, W = gray.shape
        reach = max(max(t.mask.shape) for t in templates)
        sx0, sy0, sx1, sy1 = search
        x0, y0 = max(0, int(sx0 - reach)), max(0, int(sy0 - reach))
        x1, y1 = min(W, int(sx1 + reach)), min(H, int(sy1 + reach))
        roi = gray[y0:y1, x0:x1]
        propose = float(self.cfg.get("propose_score", 0.45))
        part_score = float(self.cfg.get("part_score", 0.62)) + (0.06 if strict else 0.0)
        minimum = int(self.cfg.get("min_votes", 2)) + (1 if strict else 0)
        window = int(self.cfg.get("refine_px", 6))
        candidates = []   # (rank, BodyMatch)
        for template in templates:
            th, tw = template.mask.shape
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            response = cv2.matchTemplate(roi, template.gray, cv2.TM_CCOEFF_NORMED, mask=template.mask)
            response = np.nan_to_num(response, copy=False, nan=-1, posinf=-1, neginf=-1)
            for _ in range(int(self.cfg.get("max_candidates", 2))):
                _, score, _, (lx, ly) = cv2.minMaxLoc(response)
                if score < propose:
                    break
                response[max(0, ly - 4):ly + 5, max(0, lx - 4):lx + 5] = -1
                center = (x0 + lx + template.offset[0], y0 + ly + template.offset[1])
                if accept(center) is None:
                    continue
                verified = self._verify(gray, template, x0 + lx, y0 + ly, window, part_score)
                if verified is None or len(verified) < minimum:
                    continue
                color = self._color(frame, template, x0 + lx, y0 + ly)
                if color < float(self.cfg.get("min_color", 0.45)):
                    continue
                weights = np.array([v[1] for v in verified])
                c = tuple(float(v) for v in np.average([v[0] for v in verified], axis=0, weights=weights))
                penalty = accept(c)
                if penalty is None:
                    continue
                mean = float(weights.mean())
                rank = (mean + len(verified) / max(1, len(template.parts)) + 0.2 * color
                        - 0.3 * penalty + (0.05 if template.dynamic else 0))
                candidates.append((rank, BodyMatch(c, mean, len(verified), template.name, template.facing)))
        return self._unambiguous(candidates)

    def _unambiguous(self, candidates):
        """取排名最高者；若另一个相距较远的候选几乎一样好（另一位外观相近的玩家），本帧放弃。
        名牌被遮挡时宁可丢一帧，也不把攻击框画到别人身上。"""
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        best_rank, best = candidates[0]
        separation = float(self.cfg.get("rival_separation_px", 20))
        margin = float(self.cfg.get("rival_margin", 0.15))
        for rank, other in candidates[1:]:
            if math.dist(other.center, best.center) >= separation and best_rank - rank < margin:
                return None
        return best

    def _verify(self, gray, template, tx, ty, window, threshold):
        """分块在提名位置 ±window 内独立匹配；返回指向一致名牌中心的 [(center, score)]。"""
        H, W = gray.shape
        votes = []
        for part in template.parts:
            ph, pw = part.mask.shape
            ox = tx + template.offset[0] - part.offset[0]
            oy = ty + template.offset[1] - part.offset[1]
            X0, Y0 = int(round(ox)) - window, int(round(oy)) - window
            X1, Y1 = X0 + pw + 2 * window, Y0 + ph + 2 * window
            if X0 < 0 or Y0 < 0 or X1 > W or Y1 > H:
                continue
            r = cv2.matchTemplate(gray[Y0:Y1, X0:X1], part.gray, cv2.TM_CCOEFF_NORMED, mask=part.mask)
            r = np.nan_to_num(r, nan=-1, posinf=-1, neginf=-1)
            _, score, _, (lx, ly) = cv2.minMaxLoc(r)
            if score >= threshold:
                votes.append(((X0 + lx + part.offset[0], Y0 + ly + part.offset[1]), float(score)))
        if not votes:
            return None
        # 与得分最高的分块距离 ≤ cluster_px 的才计票，防止分块各自跑到不同位置
        radius = float(self.cfg.get("cluster_px", 6))
        anchor = max(votes, key=lambda v: v[1])[0]
        return [v for v in votes if math.dist(v[0], anchor) <= radius]

    def _color(self, frame, template, x, y):
        h, w = template.mask.shape
        patch = frame[y:y + h, x:x + w]
        if patch.shape[:2] != (h, w) or template.hue is None:
            return 1.0
        return float(cv2.compareHist(template.hue, _hue_hist(patch, template.mask), cv2.HISTCMP_INTERSECT))
