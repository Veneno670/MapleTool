"""只绘制同帧图像；隐藏页面不做像素转换。"""
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QImage, QPainter, QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QCheckBox
from m7.theme import label


class ImageCanvas(QWidget):
    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.setMinimumSize(320, 180)

    def image_rect(self):
        if self.image.isNull():
            return QRectF()
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        return QRectF((self.width()-w)/2, (self.height()-h)/2, w, h)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0b131c"))
        if not self.image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.image_rect(), self.image)
        else:
            painter.setPen(QColor("#8ca2b5"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无画面")


class PreviewPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.frame = None
        self.stale = False
        self._rendered = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label("感知画面", "title"))
        layout.addWidget(label("几何模拟场景 · 青色人物框 / 绿色怪物框 / 紫色攻击范围", "muted"))
        row = QHBoxLayout()
        self.overlay_box = QCheckBox("显示同帧识别标注")
        self.overlay_box.setChecked(True)
        row.addWidget(self.overlay_box)
        row.addStretch()
        layout.addLayout(row)
        self.canvas = ImageCanvas()
        layout.addWidget(self.canvas, 1)
        self.info = label("暂无画面", "muted")
        layout.addWidget(self.info)
        self.overlay_box.toggled.connect(self._render)

    def set_overlay(self, enabled):
        self.overlay_box.setChecked(enabled)

    def set_frame(self, frame, stale):
        if frame is not self.frame:
            self._rendered = None
        self.frame, self.stale = frame, stale
        if frame is None:
            self.canvas.image = QImage()
            self._rendered = None
            self.info.setText("暂无画面 · 当前数据源未提供图像")
            self.canvas.update()
        else:
            self.info.setText(f"帧 #{frame.frame_id}  ·  时间戳 {frame.timestamp:.2f}  ·  " +
                              ("感知过期 · 历史画面" if stale else "同帧模拟数据"))
        if self.isVisible():
            self._render()

    def _render(self, *_):
        if not self.isVisible() or self.frame is None:
            return
        overlay = self.overlay_box.isChecked() and not self.stale
        key = (self.frame.frame_id, overlay)
        if self._rendered == key:
            return
        pixels = self.frame.overlay if overlay and self.frame.overlay is not None else self.frame.image
        h, w, _ = pixels.shape
        self.canvas.image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format.Format_BGR888).copy()
        self._rendered = key
        self.canvas.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._render()

