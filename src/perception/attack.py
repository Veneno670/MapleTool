"""世界坐标攻击判定，仅输出几何观察。"""
from dataclasses import dataclass, asdict
import math


def _coordinates(value, size):
    try:
        values = tuple(float(v) for v in value)
        return values if len(values) == size and all(math.isfinite(v) for v in values) else None
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class AttackView:
    """in_range 和 nearest_outside 只包含新鲜、世界几何有效的目标。"""
    box_world: tuple | None
    box_screen: tuple | None
    in_range: tuple[int, ...]
    nearest_outside: int | None

    def brief(self):
        return asdict(self)


def evaluate_attack(world_feet, tracks, skill, facing="right", projection=None):
    feet = _coordinates(world_feet, 2)
    if feet is None:
        return AttackView(None, None, (), None)
    limits = skill.get("range", skill)
    lt, rb = _coordinates(limits.get("lt"), 2), _coordinates(limits.get("rb"), 2)
    offset = _coordinates(skill.get("origin_offset", (0, 0)), 2)
    if lt is None or rb is None or offset is None or rb[0] <= lt[0] or rb[1] <= lt[1]:
        raise ValueError("技能范围/原点偏移无效")
    if facing not in ("left", "right"):
        raise ValueError("朝向必须为 left/right")
    left, right = lt[0], rb[0]
    if skill.get("needs_facing", False) and facing == "left":
        left, right = -right, -left
        offset = (-offset[0], offset[1])
    # 世界 y 向下；原点偏移是脚底到技能原点的世界向量。
    box = (feet[0] + offset[0] + left, feet[1] + offset[1] + lt[1],
           right - left, rb[1] - lt[1])
    screen = projection.box_to_screen(box) if projection is not None else None
    in_range, outside = [], []
    for track in tracks:
        anchor = _coordinates(track.world, 2)
        target = _coordinates(track.world_bbox, 4)
        if not track.fresh or anchor is None or target is None or target[2] <= 0 or target[3] <= 0:
            continue
        overlap = (target[0] < box[0] + box[2] and target[0] + target[2] > box[0] and
                   target[1] < box[1] + box[3] and target[1] + target[3] > box[1])
        if overlap:
            in_range.append(track.track_id)
        else:
            outside.append((math.dist(feet, anchor), track.track_id))
    return AttackView(box, tuple(screen) if screen is not None else None,
                      tuple(in_range), min(outside)[1] if outside else None)
