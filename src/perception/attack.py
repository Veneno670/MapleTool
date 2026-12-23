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
    min_overlap_area: float = 0
    judge_box_world: tuple | None = None    # 位置有误差时的保守判定框（只用于命中判定）
    error_world: tuple | None = None        # 判定框内缩量（世界像素），来源是位置误差半宽
    polygon_world: tuple | None = None      # 攻击范围四个顶点（世界）；梯形技能按朝向近窄远宽，矩形技能为四角
    polygon_screen: tuple | None = None     # 同上，屏幕坐标（同帧标注画这个）
    inset_reason: str | None = None         # 内缩档位（src/perception/attack_inset.py）：strong/weak/settled/just_stopped/moving/long_lost

    def brief(self):
        return asdict(self)


def evaluate_attack(world_feet, tracks, skill, facing="right", projection=None, min_overlap_area=0,
                    error_screen=None, *, hit_mode="overlap"):
    """位置有误差时按最坏情况仍命中的目标施法：判定框内缩，绝不放宽攻击框（02A §9.1）。

    error_screen 是自己脚底位置的误差半宽（屏幕像素）。怪物坐标由同一投影推得，
    世界侧的锚点误差共享并相互抵消，所以只内缩屏幕侧误差换算到世界的部分。
    """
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
    error = (0., 0.) if error_screen is None else _coordinates(error_screen, 2)
    if error is None or error[0] < 0 or error[1] < 0:
        # 误差无效（NaN/负数/长度错误）：本帧不输出可用攻击几何
        return AttackView(None, None, (), None)
    from src.common.skills import attack_bounds, attack_polygon, hit_bounds, mob_intersects
    bounds = attack_bounds(skill, facing)
    left, top, right, bottom = bounds
    box = (feet[0]+left, feet[1]+top, right-left, bottom-top)
    screen = projection.box_to_screen(box) if projection is not None else None
    polygon = tuple((feet[0]+px, feet[1]+py) for px, py in attack_polygon(bounds))
    polygon_screen = (tuple(tuple(projection.to_screen(p)) for p in polygon)
                      if projection is not None else None)
    scale = projection.scale if projection is not None else 1.
    inset = (error[0]*scale, error[1]*scale)
    # 判定框与战斗层（技能泛化、朝向重算、首次施法、持续按键）共用 hit_bounds
    judge = hit_bounds(skill, facing, inset if error != (0., 0.) else None)
    usable = judge is not None
    judge_box = None if judge is None else (
        feet[0]+judge[0], feet[1]+judge[1], judge[2]-judge[0], judge[3]-judge[1])
    in_range, outside = [], []
    for track in tracks:
        anchor = _coordinates(track.world, 2)
        target = _coordinates(track.world_bbox, 4)
        if not track.fresh or not getattr(track, 'attack_ready', True) or anchor is None or target is None or target[2] <= 0 or target[3] <= 0:
            continue
        overlap = usable and mob_intersects(target, judge, *feet, min_overlap_area,
                                            mode=hit_mode, foot_x=anchor[0])
        if overlap:
            in_range.append(track.track_id)
        else:
            outside.append((math.dist(feet, anchor), track.track_id))
    return AttackView(box, tuple(screen) if screen is not None else None,
                      tuple(in_range), min(outside)[1] if outside else None, min_overlap_area,
                      judge_box, (inset[0], inset[1]) if error != (0., 0.) else None,
                      polygon, polygon_screen)
