"""只绘制同帧图像；隐藏页面不做像素转换。"""
from collections import deque
import time
import numpy as np
from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QImage, QPainter, QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QCheckBox
from src.ui.theme import label


class ImageCanvas(QWidget):
    presented = Signal(object)

    def __init__(self):
        super().__init__()
        self.image = QImage()
        self.frame_key = None
        self._painted_key = None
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
            if self.frame_key is not None and self.frame_key != self._painted_key:
                self._painted_key = self.frame_key
                self.presented.emit(self.frame_key)
        else:
            painter.setPen(QColor("#8ca2b5"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无画面")


class PreviewPanel(QWidget):
    def __init__(self, *, clock=time.perf_counter):
        super().__init__()
        self.frame = None
        self.stale = False
        self._rendered = None
        self._clock = clock
        self._paint_times = deque(maxlen=240)
        self._latency_ms = None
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
        self.canvas.presented.connect(self._presented)
        layout.addWidget(self.canvas, 1)
        self.info = label("暂无画面", "muted")
        layout.addWidget(self.info)
        self.overlay_box.toggled.connect(self._render)

    def set_overlay(self, enabled):
        self.overlay_box.setChecked(enabled)

    def set_frame(self, frame, stale, *, update_info=True):
        self.frame, self.stale = frame, stale
        if frame is None:
            self.canvas.image = QImage()
            self.canvas.frame_key = self.canvas._painted_key = None
            self._paint_times.clear()
            self._latency_ms = None
            self._rendered = None
            self.info.setText("暂无画面 · 当前数据源未提供图像")
            self.canvas.update()
        elif update_info:
            self.info.setText(f"帧 #{frame.frame_id}  ·  时间戳 {frame.timestamp:.2f}  ·  " +
                              ("感知过期 · 历史画面" if stale else "同帧模拟数据"))
        if self.isVisible():
            self._render()

    def _render(self, *_):
        if not self.isVisible() or self.frame is None:
            return
        overlay = self.overlay_box.isChecked() and not self.stale
        key = (self.frame.frame_id, self.frame.timestamp, overlay)
        if self._rendered == key:
            return
        pixels = self.frame.overlay if overlay and self.frame.overlay is not None else self.frame.image
        h, w, _ = pixels.shape
        self.canvas.image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format.Format_BGR888).copy()
        self.canvas.frame_key = (self.frame.frame_id, self.frame.timestamp)
        self._rendered = key
        self.canvas.update()

    def _presented(self, key):
        now = self._clock()
        self._paint_times.append(now)
        self._latency_ms = max(0., (now - key[1]) * 1000)

    def metrics(self):
        now = self._clock()
        recent = [t for t in self._paint_times if now - t <= 1.]
        intervals = np.diff(recent) * 1000
        return {'fps': len(recent), 'latency_ms': self._latency_ms,
                'interval_p95_ms': float(np.percentile(intervals, 95)) if len(intervals) else None}

    def showEvent(self, event):
        super().showEvent(event)
        self._render()



def anticheat_overlay(frame, anticheat, bound_frame_id, stale):
    """Only an adapter-supplied explicit frame binding permits M6 drawing."""
    if frame is None or stale or type(bound_frame_id) is not int or bound_frame_id != frame.frame_id or not isinstance(anticheat,dict):
        return frame
    import math
    import cv2
    from src.ui.contracts import FrameView
    pixels = (frame.overlay if frame.overlay is not None else frame.image).copy()
    height,width = pixels.shape[:2]
    def coords(value,n):
        return isinstance(value,(tuple,list)) and len(value)==n and all(type(v) in (int,float) and math.isfinite(v) and abs(v)<100000 for v in value)
    for key in ("dialog_bbox","arena_roi"):
        box=anticheat.get(key)
        if coords(box,4):
            x,y,w,h=map(int,box)
            if w>0 and h>0:
                cv2.rectangle(pixels,(max(0,min(width-1,x)),max(0,min(height-1,y))),(max(0,min(width-1,x+w)),max(0,min(height-1,y+h))),(80,190,255),2)
    target=anticheat.get("target")
    if coords(target,2) and 0<=target[0]<width and 0<=target[1]<height:
        cv2.circle(pixels,tuple(map(int,target)),7,(80,190,255),2)
    return FrameView(frame.frame_id,frame.timestamp,frame.image,pixels,frame.frame_id)
