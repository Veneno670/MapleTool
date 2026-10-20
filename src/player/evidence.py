"""单帧视觉证据：名牌（整牌/分段）、勋章、帽子、整身，并按脚底坐标聚成候选簇（06A §5）。

坐标约定：所有证据都换算成**脚底屏幕坐标**再比较（06A §4）。每个模板事先算好
“模板左上角 → 脚底”的位移 ``d``，匹配位置 ``loc`` 对应的脚底就是 ``loc + d``。

只有整牌名字有区分度（别人的名字文字不同），所以只有它能成为强证据；其余部位都可能和别人
相似，只能作为弱证据维持已建立的跟踪，并且至少两种不同部位指向同一脚底才构成候选。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

STRONG = 'name_full'
WEAK_KINDS = ('name_part', 'medal', 'hat', 'body')


@dataclass(frozen=True)
class Evidence:
    kind: str
    score: float
    feet: tuple[float, float]
    box: tuple[int, int, int, int]       # 匹配到的模板在画面上的 (x, y, w, h)
    part: str = ''
    strong: bool = False
    plate: float | None = None           # 名牌底板颜色一致率（仅名字）


@dataclass(frozen=True)
class Cluster:
    feet: tuple[float, float]
    evidence: tuple[Evidence, ...]
    kinds: frozenset

    @property
    def strong(self) -> bool:
        return any(e.strong for e in self.evidence)

    @property
    def score(self) -> float:
        return max(e.score for e in self.evidence)

    def brief(self) -> dict:
        return {'feet': [round(v, 1) for v in self.feet], 'strong': self.strong,
                'kinds': sorted(self.kinds), 'score': round(self.score, 3)}


@dataclass(frozen=True)
class _Template:
    kind: str
    part: str
    image: np.ndarray          # float32，灰度（名字/勋章）或 BGR（帽子/整身）
    mask: np.ndarray | None    # 与 image 同尺寸的掩码（帽子/整身）
    d: tuple[float, float]     # 模板左上角 → 脚底
    threshold: float

    @property
    def size(self):
        return self.image.shape[1], self.image.shape[0]


def mirrored_pair(kind, image, mask, d, threshold, tag=''):
    """带掩码模板的原图与水平镜像；``d`` 为模板左上角 → 脚底。

    镜像绕**脚底竖轴**翻转：游戏按人物原点（脚底）翻转精灵，名牌中心不一定正好在这条轴上。
    """
    h, w = image.shape[:2]
    img = image.astype(np.float32)
    m = (mask > 0).astype(np.uint8)
    return [_Template(kind, tag+'normal', img, m, (float(d[0]), float(d[1])), threshold),
            _Template(kind, tag+'mirror', np.ascontiguousarray(img[:, ::-1]),
                      np.ascontiguousarray(m[:, ::-1]), (float(w-d[0]), float(d[1])), threshold)]


@dataclass
class ScanState:
    """整帧扫描的分帧进度：超出预算的剩余区域留到下一帧继续（06A §5.4）。"""
    next_band: int = 0
    found: list = field(default_factory=list)


def _f32(image: np.ndarray) -> np.ndarray:
    # 模板是 float32；只转换要匹配的裁剪，不每帧转换整张画面
    return image if image.dtype == np.float32 else image.astype(np.float32)


def _sanitize(score: np.ndarray) -> np.ndarray:
    # 平坦区域的归一化相关没有定义；一律当作不匹配，不能让 NaN/inf 当成高分
    np.nan_to_num(score, copy=False, nan=-1., posinf=-1., neginf=-1.)
    return score


def _peaks(score: np.ndarray, threshold: float, radius: int, limit: int):
    """非极大值抑制取峰：返回 [(分数, (x, y))]，按分数降序。"""
    work = score.copy()
    out = []
    r = max(1, int(radius))
    while len(out) < limit:
        _, value, _, (x, y) = cv2.minMaxLoc(work)
        if value < threshold:
            break
        out.append((float(value), (x, y)))
        work[max(0, y-r):y+r+1, max(0, x-r):x+r+1] = -2.
    return out


class EvidenceExtractor:
    def __init__(self, templates, params, exclude=()):
        self.t, self.p = templates, params
        self.exclude = tuple(tuple(int(v) for v in rect) for rect in exclude)
        fo = templates.feet_offset
        W, H = templates.nametag.shape[1], templates.nametag.shape[0]
        self.tag_size = (W, H)
        text = templates.name_text
        bx, by, bw, bh = text.box
        # 文字框左上角 → 名牌中心 → 脚底
        d_text = (W/2-bx+fo[0], H/2-by+fo[1])
        self.name = _Template(STRONG, 'full', text.gray, None, d_text, params.name_strong_score)
        self.plate = text.plate
        self.plate_color = text.color.astype(np.int16)
        self.parts = tuple(
            _Template('name_part', str(i), np.ascontiguousarray(text.gray[:, c0:c1]), None,
                      (d_text[0]-c0, d_text[1]), params.name_part_score)
            for i, (c0, c1) in enumerate(text.columns))
        self.weak = list(self.parts)
        medal = cv2.cvtColor(templates.medal, cv2.COLOR_BGR2GRAY).astype(np.float32)
        mh, mw = medal.shape
        mo = templates.medal_offset
        d_medal = (mw/2-mo[0]+fo[0], mh/2-mo[1]+fo[1])
        edge = max(4, int(math.ceil(mw*.1)))
        self.weak += [
            _Template('medal', 'whole', medal, None, d_medal, params.medal_score),
            _Template('medal', 'left', np.ascontiguousarray(medal[:, :edge]), None, d_medal,
                      params.medal_score),
            _Template('medal', 'right', np.ascontiguousarray(medal[:, mw-edge:]), None,
                      (d_medal[0]-(mw-edge), d_medal[1]), params.medal_score)]
        if templates.feature is not None:
            self.weak += self._mirrored('hat', templates.feature, templates.feature_mask,
                                        templates.feature_offset, params.hat_score)
        self.body_box_d = None
        if templates.body is not None:
            self.weak += self._mirrored('body', templates.body, templates.body_mask,
                                        templates.body_offset, params.body_score)
            bh_, bw_ = templates.body.shape[:2]
            ox, oy = templates.body_offset
            # 身体框（左上角相对脚底）与尺寸：仅用于输出 body_box
            self.body_box_d = (-(ox+fo[0]), -(oy+fo[1]), bw_, bh_)
        self.scan = ScanState()
        self._coarse_templates = None
        self.learned_hit = None

    def _mirrored(self, kind, image, mask, offset, threshold):
        """原图与水平镜像各一份；``offset`` 是模板左上角 → 名牌中心。"""
        fo = self.t.feet_offset
        d = (offset[0]+fo[0], offset[1]+fo[1])
        if kind == 'body':
            mask = self.strip_tags(mask, d)
        return mirrored_pair(kind, image, mask, d, threshold)

    def strip_tags(self, mask: np.ndarray, d) -> np.ndarray:
        """从整身掩码里去掉名牌与称号区域（``d``：模板左上角 → 脚底）。

        截取时整身框包含名牌，但整身是“名牌被挡时”的弱证据：名牌像素留在里面，名字一被挡整身分数
        就跟着掉；而且它和名字证据不再独立，“两种部位指向同一处”的规则会被同一块像素重复计数。
        """
        out = (mask > 0).astype(np.uint8)*255
        fo, (W, H) = self.t.feet_offset, self.tag_size
        cx, cy = d[0]-fo[0], d[1]-fo[1]          # 名牌中心在模板里的坐标
        mh, mw = self.t.medal.shape[:2]
        mo = self.t.medal_offset
        for (x, y), (w, h) in (((cx, cy), (W, H)), ((cx+mo[0], cy+mo[1]), (mw, mh))):
            x0, y0 = int(math.floor(x-w/2))-1, int(math.floor(y-h/2))-1
            x1, y1 = int(math.ceil(x+w/2))+1, int(math.ceil(y+h/2))+1
            out[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = 0
        return out

    # ---- 几何 ----

    def nametag_box(self, feet):
        fo, (W, H) = self.t.feet_offset, self.tag_size
        cx, cy = feet[0]-fo[0], feet[1]-fo[1]
        return (cx-W/2, cy-H/2, W, H)

    def body_box(self, feet):
        if self.body_box_d is None:
            return None
        dx, dy, w, h = self.body_box_d
        return (feet[0]+dx, feet[1]+dy, w, h)

    def _excluded(self, x, y, w, h) -> bool:
        return any(x < ex+ew and ex < x+w and y < ey+eh and ey < y+h
                   for ex, ey, ew, eh in self.exclude)

    # ---- 名牌颜色核对 ----

    def plate_ratio(self, color: np.ndarray, x: int, y: int) -> float:
        """文字框内底板像素与模板颜色一致的比例；别人的名牌底板不同，在这里被排除。"""
        h, w = self.plate.shape
        if x < 0 or y < 0 or y+h > color.shape[0] or x+w > color.shape[1]:
            return 0.
        crop = color[y:y+h, x:x+w].astype(np.int16)
        diff = np.abs(crop-self.plate_color).max(axis=2)
        total = int(self.plate.sum())
        if total == 0:
            return 1.
        return float(((diff <= self.p.plate_color_tol) & self.plate).sum()) / total

    def _name_evidence(self, score, x, y, color) -> Evidence:
        w, h = self.name.size
        plate = self.plate_ratio(color, x, y)
        return Evidence(STRONG, score, (x+self.name.d[0], y+self.name.d[1]), (x, y, w, h),
                        'full', False, plate)

    def _qualified(self, ev: Evidence) -> bool:
        return ev.score >= self.p.name_strong_score and ev.plate >= self.p.plate_color_min

    def _finalize_names(self, names):
        """强证据的区分度门槛：分数、底板颜色，以及比任何别处的峰高出 ``name_strong_margin``。"""
        out = []
        for ev in names:
            rivals = [o.score for o in names
                      if o is not ev and math.dist(o.feet, ev.feet) > self.p.cluster_px]
            margin_ok = not rivals or ev.score-max(rivals) >= self.p.name_strong_margin
            if self._qualified(ev) and margin_ok:
                out.append(Evidence(STRONG, ev.score, ev.feet, ev.box, 'full', True, ev.plate))
            elif self._qualified(ev):
                # 分数与底板都够，只是别处有同样好的峰：记为 rival，身份状态机据此报告“多个强峰”
                out.append(Evidence('name_part', ev.score, ev.feet, ev.box, 'rival', False, ev.plate))
            else:
                # 未达强门槛的整牌峰只相当于一段名字：可以维持跟踪，不能建立或替换身份
                out.append(Evidence('name_part', ev.score, ev.feet, ev.box, 'full', False, ev.plate))
        return out

    # ---- 区域匹配 ----

    def _region(self, tpl: _Template, center, radius, shape):
        """使脚底落在 center±radius 方框内的模板左上角范围对应的画面裁剪。"""
        w, h = tpl.size
        H, W = shape[:2]
        lx0 = int(math.floor(center[0]-tpl.d[0]-radius))
        ly0 = int(math.floor(center[1]-tpl.d[1]-radius))
        lx1 = int(math.ceil(center[0]-tpl.d[0]+radius))
        ly1 = int(math.ceil(center[1]-tpl.d[1]+radius))
        x0, y0 = max(0, lx0), max(0, ly0)
        x1, y1 = min(W, lx1+w), min(H, ly1+h)
        if x1-x0 < w or y1-y0 < h:
            return None
        return x0, y0, x1, y1

    def _match(self, tpl: _Template, image, x0, y0, x1, y1):
        crop = _f32(image[y0:y1, x0:x1])
        if tpl.mask is None:
            score = cv2.matchTemplate(crop, tpl.image, cv2.TM_CCOEFF_NORMED)
        else:
            score = cv2.matchTemplate(crop, tpl.image, cv2.TM_CCOEFF_NORMED, mask=tpl.mask)
        return _sanitize(score)

    def track(self, gray, color, center, radius, learned=()):
        """门控区域内找全部类型的证据（跟踪用），返回 (名字证据, 弱证据)。

        在线学习的整身模板按需匹配：每个模板（含镜像）要做一次带掩码的彩色匹配，6 个模板实测要
        多花 25 ms。静态模板已经在估计位置附近凑成候选簇时就不再匹配学习模板；否则按最近命中的
        顺序逐个匹配，凑成候选簇即停。
        """
        p = self.p
        names = self.local_names(gray, color, center, radius)
        weak = []
        for tpl in self.weak:
            weak += self._match_weak(tpl, gray, color, center, radius)
        near = max(p.cluster_px, radius/2)

        def formed():
            return any(math.dist(c.feet, center) <= near for c in cluster(names+weak, p.cluster_px))

        if learned and not formed():
            for pair in learned:
                found = [e for tpl in pair for e in self._match_weak(tpl, gray, color, center, radius)]
                if found:
                    weak += found
                    self.learned_hit = pair
                    if formed():
                        break
        return names, weak

    def _match_weak(self, tpl, gray, color, center, radius):
        region = self._region(tpl, center, radius, gray.shape)
        if region is None:
            return []
        image = gray if tpl.image.ndim == 2 else color
        score = self._match(tpl, image, *region)
        w, h = tpl.size
        out = []
        for value, (lx, ly) in _peaks(score, tpl.threshold, self.p.cluster_px, max(1, int(self.p.region_peaks))):
            x, y = region[0]+lx, region[1]+ly
            feet = (x+tpl.d[0], y+tpl.d[1])
            if math.dist(feet, center) > radius:
                continue
            if tpl.kind == 'body' and not self._body_blocks(tpl, image, x, y):
                continue
            out.append(Evidence(tpl.kind, value, feet, (x, y, w, h), tpl.part))
        return out

    def _body_blocks(self, tpl: _Template, image, x, y) -> bool:
        """整身分块核对：上下左右四块中至少 ``body_blocks_min`` 块各自也匹配，防止只靠局部撑高总分。"""
        h, w = tpl.mask.shape
        crop = _f32(image[y:y+h, x:x+w])
        good = 0
        for ys in ((0, h//2), (h//2, h)):
            for xs in ((0, w//2), (w//2, w)):
                m = tpl.mask[ys[0]:ys[1], xs[0]:xs[1]]
                if np.count_nonzero(m) < 8:
                    continue
                part = tpl.image[ys[0]:ys[1], xs[0]:xs[1]]
                seen = crop[ys[0]:ys[1], xs[0]:xs[1]]
                value = cv2.matchTemplate(seen, part, cv2.TM_CCOEFF_NORMED, mask=m)
                value = float(_sanitize(value)[0, 0])
                good += value >= self.p.body_block_score
        return good >= self.p.body_blocks_min

    def local_names(self, gray, color, center, radius):
        """只找整牌名字（挑战者局部复核用）。"""
        region = self._region(self.name, center, radius, gray.shape)
        if region is None:
            return []
        score = self._match(self.name, gray, *region)
        names = []
        for value, (lx, ly) in _peaks(score, self.p.name_part_score, self.p.cluster_px,
                                      max(1, int(self.p.region_peaks))):
            ev = self._name_evidence(value, region[0]+lx, region[1]+ly, color)
            if math.dist(ev.feet, center) <= radius:
                names.append(ev)
        return self._finalize_names(names)

    # ---- 整帧扫描（建立身份 / 挑战者） ----

    def wide_scan(self, gray, color, budget_ms: float, coarse=None):
        """整帧找整牌名字：先粗扫取峰，再原尺度复核。返回 (证据列表, 本轮是否扫完整帧)。

        超出时间预算时剩余横带留到下一帧；一轮扫完才把结果交给身份状态机，
        这样同一轮里的多个强峰才能互相比较区分度。
        """
        p = self.p
        H, W = gray.shape
        bands = max(1, int(p.wide_bands))
        th, tw = self.name.image.shape
        edges = [round(i*H/bands) for i in range(bands+1)]
        started = time.perf_counter()
        state = self.scan
        while state.next_band < bands:
            i = state.next_band
            y0, y1 = max(0, edges[i]-th), min(H, edges[i+1]+th)
            state.found += self._scan_band(gray, color, y0, y1, coarse)
            state.next_band += 1
            if (time.perf_counter()-started)*1000 >= budget_ms and state.next_band < bands:
                return [], False
        found, state.found, state.next_band = state.found, [], 0
        # 横带有重叠，同一位置可能复核两次
        unique = []
        for ev in sorted(found, key=lambda e: -e.score):
            if all(math.dist(ev.feet, u.feet) > p.cluster_px for u in unique):
                unique.append(ev)
        return self._finalize_names(unique[:max(1, int(p.acquire_peaks))]), True

    def _scan_band(self, gray, color, y0, y1, coarse):
        p = self.p
        th, tw = self.name.image.shape
        if y1-y0 < th:
            return []
        scale = p.coarse_scale
        out = []
        if scale < 1. and coarse is not None:
            small, variants = coarse
            cy0, cy1 = int(y0*scale), min(small.shape[0], int(math.ceil(y1*scale)))
            radius = max(2, int(round(p.cluster_px*scale)))
            candidates = []
            for tpl in variants:
                if cy1-cy0 < tpl.shape[0] or small.shape[1] < tpl.shape[1]:
                    continue
                score = _sanitize(cv2.matchTemplate(_f32(small[cy0:cy1]), tpl, cv2.TM_CCOEFF_NORMED))
                for value, (lx, ly) in _peaks(score, p.coarse_score, radius, int(p.acquire_peaks)):
                    candidates.append((value, lx/scale, (ly+cy0)/scale))
            candidates.sort(key=lambda c: -c[0])
            kept = []
            for _, cx, cy in candidates:
                if all(math.hypot(cx-kx, cy-ky) > p.cluster_px for kx, ky in kept):
                    kept.append((cx, cy))
            candidates = kept[:int(p.acquire_peaks)]
            pad = int(math.ceil(2/scale))+1
            for cx, cy in candidates:
                x0, yy0 = max(0, int(cx)-pad), max(0, int(cy)-pad)
                x1, yy1 = min(gray.shape[1], int(cx)+pad+tw+1), min(gray.shape[0], int(cy)+pad+th+1)
                if x1-x0 < tw or yy1-yy0 < th:
                    continue
                s = _sanitize(cv2.matchTemplate(_f32(gray[yy0:yy1, x0:x1]), self.name.image,
                                                cv2.TM_CCOEFF_NORMED))
                _, value, _, (lx, ly) = cv2.minMaxLoc(s)
                x, y = x0+lx, yy0+ly
                if not self._excluded(x, y, tw, th):
                    out.append(self._name_evidence(float(value), x, y, color))
        else:
            score = _sanitize(cv2.matchTemplate(_f32(gray[y0:y1]), self.name.image, cv2.TM_CCOEFF_NORMED))
            for value, (lx, ly) in _peaks(score, p.coarse_score, p.cluster_px, int(p.acquire_peaks)):
                x, y = lx, ly+y0
                if not self._excluded(x, y, tw, th):
                    out.append(self._name_evidence(value, x, y, color))
        return out

    def coarse_inputs(self, gray):
        """整帧粗扫的缩小画面与缩小模板；不扫整帧的帧不必计算。

        缩小时的像素相位会让细笔画文字的相关值掉很多（实测同一张名牌 0.58~1.0），
        所以模板按 (0/1, 0/1) 四种相位各缩一份，取峰时并集；只是提名，原尺度复核才定强弱。
        """
        scale = self.p.coarse_scale
        if scale >= 1.:
            return None
        small = _f32(cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA))
        if self._coarse_templates is None:
            th, tw = self.name.image.shape
            variants = []
            for dy in range(int(round(1/scale))):
                for dx in range(int(round(1/scale))):
                    part = self.name.image[dy:, dx:]
                    size = (max(3, int(round(part.shape[1]*scale))), max(3, int(round(part.shape[0]*scale))))
                    variants.append(cv2.resize(part, size, interpolation=cv2.INTER_AREA))
            self._coarse_templates = variants
        return small, self._coarse_templates

    def reset_scan(self):
        self.scan = ScanState()


def cluster(evidence, radius: float):
    """按脚底坐标聚类；强证据优先做簇中心。单一类型的簇不构成候选（06A §5.3）。"""
    ordered = sorted(evidence, key=lambda e: (not e.strong, -e.score))
    groups: list[list[Evidence]] = []
    for ev in ordered:
        for group in groups:
            if math.dist(group[0].feet, ev.feet) <= radius:
                group.append(ev)
                break
        else:
            groups.append([ev])
    out = []
    for group in groups:
        kinds = frozenset(e.kind for e in group)
        if not any(e.strong for e in group) and len(kinds) < 2:
            # 只有一种部位不构成候选：防止单一相似部位误认，也防止把别人露出的部位拼成自己
            continue
        out.append(Cluster(group[0].feet, tuple(group), kinds))
    return out
