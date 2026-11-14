"""同帧世界视野；只读 M4 投影，UI 遮挡不计入空区证据。"""
from dataclasses import dataclass
import math

from src.perception.projection import WorldProjection


@dataclass(frozen=True)
class ViewRect:
    x0: float
    x1: float
    y0: float
    y1: float
    occlusions: tuple = ()


def view_rect(perception, cfg):
    self_obs, pose = (perception or {}).get('self', {}), (perception or {}).get('pose', {})
    # 位置依据是否成立只看人物识别的 position：visual 直接看见自己，estimated 是遮挡估计。
    if self_obs.get('position') not in ('visual', 'estimated') or not pose.get('ok'):
        return None
    try:
        # 锚点必须用人物识别给出的那一对坐标（脚底屏幕 + 同一帧脚底世界），
        # 与感知引擎里的投影保持一致；遮挡估计时两者可能与 pose 的读数不同（06A §10.4）。
        projection = WorldProjection(self_obs.get('feet_screen'), self_obs.get('feet_world'),
                                     perception.get('screen_to_world', cfg['perception']['screen_to_world']))
        x, y, w, h = cfg['perception']['mobs']['search_box']
        x0, y0 = projection.to_world((x, y))
        x1, y1 = projection.to_world((x+w, y+h))
        if self_obs.get('position') == 'estimated' and self_obs.get('error_screen'):
            # 估计位置带误差：视野矩形四边向内收缩，不能假装精确。优先用出手判定同一份按实测偏差分档的
            # 缩量（attack.error_world，世界 px）；人物识别的 error_screen 是搜索范围，会随看不见的时间越涨越大
            from src.common.skills import perception_inset
            inset = perception_inset(perception) if (perception.get('attack') or {}).get('error_world') else None
            ex, ey = inset if inset else (float(v) * projection.scale for v in self_obs['error_screen'])
            x0, x1, y0, y1 = x0+ex, x1-ex, y0+ey, y1-ey
            if x1 <= x0 or y1 <= y0:
                return None
        boxes = list(cfg['perception'].get('exclude', ()))
        if self_obs.get('body_box'):
            boxes.append(self_obs['body_box'])
        occlusions = tuple(projection.box_to_world(box) for box in boxes)
        return ViewRect(x0, x1, y0, y1, occlusions)
    except (ValueError, TypeError, KeyError):
        return None


def _linear_clip(lo, hi, ya, yb, y0, y1):
    if ya is None or yb is None or not all(math.isfinite(v) for v in (ya, yb)):
        return None
    if ya == yb:
        return (lo, hi) if y0 <= ya <= y1 else None
    a, b = sorted(((y0-ya)/(yb-ya), (y1-ya)/(yb-ya)))
    a, b = max(0, a), min(1, b)
    return (lo+(hi-lo)*a, lo+(hi-lo)*b) if a < b else None


def visible_intervals(lo, hi, surface_y, rect, cfg):
    """表面在视野内的 x 段；支持斜坡函数，不能用平台平均 y。"""
    if rect is None or hi <= lo:
        return []
    margin = cfg['view']['margin_px']
    left, right = max(lo, rect.x0+margin), min(hi, rect.x1-margin)
    if left >= right:
        return []
    y0, y1 = rect.y0+margin, rect.y1-margin
    surface = surface_y if callable(surface_y) else lambda x: surface_y
    # 真实拓扑按 foothold 端点精确分段；通用表面函数才用 10px 细分。
    platform = getattr(surface_y,'__self__',None)
    if getattr(platform,'segments',None):
        cuts = sorted({left,right} | {x for s in platform.segments for x in (s.x1,s.x2) if left < x < right})
    else:
        n = max(1, math.ceil((right-left)/10))
        cuts = [left+(right-left)*i/n for i in range(n+1)]
    pieces = []
    for a,b in zip(cuts,cuts[1:]):
        piece = _linear_clip(a, b, surface(a), surface(b), y0, y1)
        if piece is None:
            continue
        pending = [piece]
        for bx, by, bw, bh in rect.occlusions:
            blocked = _linear_clip(max(a, bx), min(b, bx+bw),
                                   surface(max(a, bx)), surface(min(b, bx+bw)), by, by+bh) if max(a,bx) < min(b,bx+bw) else None
            if blocked is not None:
                pending = [(l, min(r, blocked[0])) for l, r in pending if l < blocked[0]] + [
                    (max(l, blocked[1]), r) for l, r in pending if r > blocked[1]]
        pieces.extend((l,r) for l,r in pending if r > l)
    return merge_intervals(pieces)


def merge_intervals(pieces):
    result = []
    for lo, hi in sorted(pieces):
        if result and lo <= result[-1][1]+1e-7:
            result[-1] = (result[-1][0], max(result[-1][1], hi))
        else:
            result.append((lo, hi))
    return result


def visible_fraction(lo, hi, surface_y, rect, cfg):
    if hi <= lo:
        return 0.
    return min(1., sum(b-a for a,b in visible_intervals(lo, hi, surface_y, rect, cfg))/(hi-lo))
