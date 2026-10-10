"""以同帧脚底锚点换算屏幕与世界坐标，消除镜头跟随位移。"""

from dataclasses import dataclass
import math


def _coordinates(values, count):
    try:
        result = tuple(float(value) for value in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("坐标必须是有限数值") from exc
    if len(result) != count or not all(math.isfinite(value) for value in result):
        raise ValueError("坐标长度无效或包含非有限数值")
    return result


@dataclass(frozen=True)
class WorldProjection:
    player_feet: tuple[float, float]
    world_feet: tuple[float, float]
    scale: float

    def __post_init__(self):
        object.__setattr__(self, "player_feet", _coordinates(self.player_feet, 2))
        object.__setattr__(self, "world_feet", _coordinates(self.world_feet, 2))
        try:
            scale = float(self.scale)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("比例必须为有限正数") from exc
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError("比例必须为有限正数")
        object.__setattr__(self, "scale", scale)

    def to_world(self, point):
        x, y = _coordinates(point, 2)
        return (self.world_feet[0] + (x - self.player_feet[0]) * self.scale,
                self.world_feet[1] + (y - self.player_feet[1]) * self.scale)

    def to_screen(self, point):
        x, y = _coordinates(point, 2)
        return (self.player_feet[0] + (x - self.world_feet[0]) / self.scale,
                self.player_feet[1] + (y - self.world_feet[1]) / self.scale)

    def box_to_world(self, screen_xywh):
        x, y, w, h = self._box(screen_xywh)
        wx, wy = self.to_world((x, y))
        return wx, wy, w * self.scale, h * self.scale

    def box_to_screen(self, world_xywh):
        x, y, w, h = self._box(world_xywh)
        sx, sy = self.to_screen((x, y))
        return sx, sy, w / self.scale, h / self.scale

    @staticmethod
    def _box(box):
        result = _coordinates(box, 4)
        if result[2] < 0 or result[3] < 0:
            raise ValueError("框的宽高不能为负数")
        return result
