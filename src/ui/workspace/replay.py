"""Offline viewer. All decoder and recognizer operations run on the history worker."""
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

from src.common.config import ROOT
from src.review.replay import Replay
from src.ui.workspace.widgets import button, label


class ReplayWorker:
    source = None

    def close(self):
        if self.source is not None:
            self.source.close()
            self.source = None

    def open(self, path, stop):
        self.close()
        self.source = Replay(path, stop)
        return self.source.count

    def render(self, index, map_id, stop, progress):
        src = self.source
        image, caption = src.render(index, map_id, stop, progress)
        delay = 0
        if index+1 < src.count:
            delay = max(1, min(2147483647, round((src.frame(index+1).t-src.frame(index).t)*1000)))
        return image, caption, delay


class ReplayPanel(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.worker = ReplayWorker()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._advance)
        self.still = None
        self.pixmap = None
        self.count = self.index = 0
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.snapshot = button('停止截图', self.open_snapshot)
        self.snapshot.setEnabled(False)
        row.addWidget(self.snapshot)
        row.addWidget(button('打开帧目录…', self.pick_directory))
        row.addWidget(button('打开图片或录像…', self.pick_file))
        row.addStretch()
        self.recompute = QCheckBox('按当前配置重算识别')
        row.addWidget(self.recompute)
        self.maps = QComboBox()
        self.maps.addItems(sorted(p.parent.name for p in (ROOT/'data/maps').glob('*/map.json')
                                  if p.parent.name.isdecimal()))
        row.addWidget(self.maps)
        layout.addLayout(row)
        self.caption = label('仅查看本地素材。重算使用所选地图及当前角色模板，不产生游戏输入。', 'muted')
        layout.addWidget(self.caption)
        self.canvas = QLabel()
        self.canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.canvas.setStyleSheet('background:#0D0D10;border-radius:8px;color:#ABABB2;')
        layout.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.previous = button('上一帧', lambda: self.seek(self.index-1))
        self.play = button('播放', self.toggle)
        self.following = button('下一帧', lambda: self.seek(self.index+1))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setTracking(False)
        self.slider.valueChanged.connect(self.seek)
        self.slider.sliderPressed.connect(self.pause)
        for control in (self.previous, self.play, self.following, self.slider):
            row.addWidget(control)
        layout.addLayout(row)
        self.reset()
        self.recompute.toggled.connect(self.refresh)
        self.maps.currentIndexChanged.connect(self.refresh)

    def reset(self):
        self.pause()
        self.host.pool.submit(self.worker.close)
        self.count = self.index = 0
        self.pixmap = self.still = None
        self.snapshot.setEnabled(False)
        self.recompute.setChecked(False)
        self.canvas.setText('运行日志不含连续画面。请选择截图、帧目录或录像。')
        self.caption.setText('离线只读  ·  重算使用当前角色模板及所选地图，结果不计入历史验收。')
        self._controls()

    def bind_session(self, directory, session):
        name = (session.stop.get('stop_snapshot') or {}).get('image_path')
        if name:
            root = (directory/'shots'/'stops').resolve()
            path = (root / Path(name).name).resolve()
            if path.parent == root and path.suffix.lower() == '.png' and path.is_file():
                self.still = path
                self.snapshot.setEnabled(True)
        self.maps.setCurrentIndex(self.maps.findText(str(session.info.get('map_id'))))

    def open_snapshot(self):
        if self.still:
            self.open_source(self.still)

    def pick_directory(self):
        self.pause()
        path = QFileDialog.getExistingDirectory(self, '选择含 index.jsonl、frames.jsonl 或 meta.json 的目录')
        if path:
            self.open_source(Path(path))

    def pick_file(self):
        self.pause()
        path, _ = QFileDialog.getOpenFileName(self, '选择本地图片或录像', '', '媒体 (*.png *.jpg *.jpeg *.avi *.mp4 *.mkv)')
        if path:
            self.open_source(Path(path))

    def open_source(self, path):
        self.pause()
        self.count = self.index = 0
        self.pixmap = None
        self.canvas.setText('正在读取素材…')
        self.caption.setText(path.name)
        self._controls()
        worker = self.worker
        def loaded(count):
            self.count = count
            self.slider.setRange(0, count-1)
            self.seek(0)
        self.host.submit('正在打开素材', lambda c, p: worker.open(path, c), loaded, media=True)

    def _controls(self):
        self.previous.setEnabled(self.index > 0)
        self.following.setEnabled(self.index+1 < self.count)
        self.slider.setEnabled(self.count > 1)
        self.play.setEnabled(self.count > 1)
        self.slider.blockSignals(True)
        self.slider.setValue(self.index)
        self.slider.blockSignals(False)

    def hideEvent(self, event):
        self.pause()
        super().hideEvent(event)

    def pause(self):
        self.timer.stop()
        self.playing = False
        self.play.setText('播放')

    def toggle(self):
        if self.playing:
            self.pause()
        else:
            self.playing = True
            self.play.setText('暂停')
            self._render(0 if self.index+1 >= self.count else self.index+1)

    def refresh(self):
        if self.count:
            self.seek(self.index)

    def seek(self, index):
        self.pause()
        if 0 <= index < self.count:
            self._render(index)

    def _advance(self):
        if self.playing:
            self._render(self.index+1)

    def _render(self, index):
        map_id = self.maps.currentText() if self.recompute.isChecked() else None
        if map_id == '':
            self.pause()
            self.host.status.setText('请先选择重算地图')
            return
        worker = self.worker
        started = monotonic()
        def display(result):
            image, caption, delay = result
            h, w = image.shape[:2]
            self.pixmap = QPixmap.fromImage(QImage(image.data, w, h, image.strides[0],
                                                   QImage.Format.Format_BGR888).copy())
            self.index = index
            self._controls()
            self._fit()
            self.caption.setText(caption)
            self.host.status.setText('离线重算  ·  使用当前配置，无实时输入' if map_id else '离线回放  ·  原始画面')
            if self.playing and delay:
                self.timer.start(max(1, delay - round((monotonic()-started)*1000)))
            else:
                self.pause()
        self.host.submit('正在重算' if map_id else '正在解码',
                         lambda c, p: worker.render(index, map_id, c, p), display, media=True)

    def _fit(self):
        if self.pixmap:
            self.canvas.setPixmap(self.pixmap.scaled(self.canvas.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()
