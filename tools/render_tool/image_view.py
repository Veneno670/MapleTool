"""Owner-thread image presentation; no map or world-coordinate rules."""

from dataclasses import dataclass
from math import ceil, floor

from PIL import Image


@dataclass
class ImageViewport:
    image_size: tuple[int, int]
    panel_size: tuple[int, int] = (1, 1)
    scale: float = 1.0
    offset: tuple[float, float] = (0.0, 0.0)
    fitted: bool = True

    def fit_to(self, size):
        self.panel_size = size
        width, height = self.image_size
        self.scale = max(.001, min(max(1, size[0] - 32) / width, max(1, size[1] - 32) / height))
        self.offset = ((size[0] - width * self.scale) / 2, (size[1] - height * self.scale) / 2)
        self.fitted = True

    def resize_panel(self, size):
        if size == self.panel_size:
            return
        if self.fitted:
            self.fit_to(size)
        else:
            old = self.panel_size
            self.offset = (self.offset[0] + (size[0] - old[0]) / 2,
                           self.offset[1] + (size[1] - old[1]) / 2)
            self.panel_size = size

    def image_to_screen(self, x, y):
        return self.offset[0] + x * self.scale, self.offset[1] + y * self.scale

    def screen_to_image(self, x, y):
        return (x - self.offset[0]) / self.scale, (y - self.offset[1]) / self.scale

    def zoom_to(self, scale, anchor=None):
        anchor = anchor or (self.panel_size[0] / 2, self.panel_size[1] / 2)
        point = self.screen_to_image(*anchor)
        self.scale = min(8.0, max(.02, scale))
        self.offset = anchor[0] - point[0] * self.scale, anchor[1] - point[1] * self.scale
        self.fitted = False

    def pan(self, dx, dy):
        self.offset = self.offset[0] + dx, self.offset[1] + dy
        self.fitted = False


def visible_image(original, viewport):
    """Crop before resampling so a zoom never allocates a full enlarged scene."""
    width, height = original.size
    panel_width, panel_height = viewport.panel_size
    left, top = viewport.screen_to_image(0, 0)
    right, bottom = viewport.screen_to_image(panel_width, panel_height)
    box = (max(0, floor(left)), max(0, floor(top)), min(width, ceil(right)), min(height, ceil(bottom)))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    size = (max(1, round((box[2] - box[0]) * viewport.scale)),
            max(1, round((box[3] - box[1]) * viewport.scale)))
    method = Image.Resampling.NEAREST if viewport.scale >= 1 else Image.Resampling.LANCZOS
    picture = original.crop(box).resize(size, method)
    return picture, viewport.image_to_screen(box[0], box[1]), (box, size)
