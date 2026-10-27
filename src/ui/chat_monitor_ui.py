"""Screen-region selection and asynchronous local chat monitor."""
from pathlib import Path
import json
import time
import cv2
import numpy as np
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl
from PySide6.QtGui import QImage, QPixmap, QDesktopServices
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QDialog, QComboBox, QSpinBox, QPlainTextEdit, QApplication, QScrollArea
from src.ui.workspace_widgets import label, button
from src.ui.template_capture import CaptureView
from src.ui.chat_monitor import white_text_image, new_lines, append_records, GameChatCapture


class ChatWorker(QThread):
    updated = Signal(object, object)
    failed = Signal(str)

    def __init__(self, region, directory, brightness, tolerance, target):
        super().__init__()
        self.target = target
        self.region, self.directory = region, directory
        self.brightness, self.tolerance = brightness, tolerance

    def run(self):
        try:
            from rapidocr_onnxruntime import RapidOCR
            engine = RapidOCR()
            previous = []
            capture = GameChatCapture(*self.target)
            try:
                last_frame = time.monotonic()
                while not self.isInterruptionRequested():
                    image = capture.frame()
                    if image is None:
                        if time.monotonic() - last_frame > 10:
                            raise RuntimeError('获取游戏画面超时，请重新开始监控')
                        self.msleep(100)
                        continue
                    last_frame = time.monotonic()
                    x,y,w,h = self.region
                    frame = image[y:y+h,x:x+w]
                    filtered = white_text_image(frame, self.brightness, self.tolerance)
                    scaled = cv2.resize(filtered, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                    padded = cv2.copyMakeBorder(scaled, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
                    result, _ = engine(padded)
                    lines = [entry[1].strip() for entry in sorted(result or [], key=lambda e: (min(p[1] for p in e[0]), min(p[0] for p in e[0]))) if entry[1].strip() and entry[2] >= .5]
                    if self.isInterruptionRequested():
                        break
                    # Preserve the last successful observation across empty OCR frames.
                    fresh = new_lines(previous, lines) if lines else []
                    rows = append_records(self.directory, fresh)
                    if lines:
                        previous = lines
                    self.updated.emit(rows, filtered)
                    for _ in range(10):
                        if self.isInterruptionRequested():
                            break
                        self.msleep(100)
            finally:
                capture.stop()
        except Exception as exc:
            self.failed.emit(str(exc))


class ChatMonitor(QWidget):
    def __init__(self, paths, back):
        super().__init__()
        self.directory = Path(paths.logs_dir) / 'chat-monitor'
        self.region = None
        self.worker = None
        self.target = None
        self.selection_capture = None
        self.selection_timer = QTimer(self)
        self.selection_timer.setInterval(300)
        self.selection_timer.timeout.connect(self.poll_selection)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(label('聊天监控 · 只记录白色文字', 'title'), 1)
        row.addWidget(button('返回工具记录', back))
        layout.addLayout(row)
        row = QHBoxLayout()
        self.select_btn = button('选择屏幕区域', self.select_region)
        self.start_btn = button('开始监控', self.start)
        self.stop_btn = button('停止监控', self.stop)
        self.stop_btn.setEnabled(False)
        for item in (self.select_btn, self.start_btn, self.stop_btn):
            row.addWidget(item)
        row.addWidget(button('打开记录目录', self.open_directory))
        layout.addLayout(row)
        row = QHBoxLayout()
        self.brightness = QSpinBox(); self.brightness.setRange(100,255); self.brightness.setValue(150)
        self.tolerance = QSpinBox(); self.tolerance.setRange(0,80); self.tolerance.setValue(35)
        row.addWidget(label('白字最低亮度')); row.addWidget(self.brightness)
        row.addWidget(label('颜色容差')); row.addWidget(self.tolerance); row.addStretch()
        layout.addLayout(row)
        self.status = label('自动锁定冒险岛怀旧服窗口。若使用屏幕截图回退，请保持聊天区域可见、不被遮挡。', 'muted')
        self.status.setWordWrap(True); layout.addWidget(self.status)
        self.preview = label('白字过滤预览（显示为黑字白底）')
        self.preview.setMaximumHeight(180); layout.addWidget(self.preview)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(3000)
        layout.addWidget(self.log, 1)
        layout.addWidget(label('每次开始记录当前可见白字，之后根据相邻画面去重。时间为北京时间；日志按日期自动保存。', 'muted'))
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        self.reload()

    def reload(self):
        self.log.clear()
        try:
            for path in sorted(self.directory.glob('*.jsonl'))[-7:]:
                with path.open(encoding='utf-8') as stream:
                    from collections import deque
                    for line in deque(stream, maxlen=3000):
                        try:
                            self.display(json.loads(line))
                        except (ValueError, KeyError, TypeError):
                            continue
        except OSError as exc:
            self.status.setText('读取记录失败：' + str(exc))

    def display(self, row):
        self.log.appendPlainText(f"[{row['time']}] {row['text']}")

    def native_window(self):
        # DesignViewport embeds the pages in a QGraphicsProxyWidget; QWidget.window()
        # returns that embedded root, not the actual desktop window.
        root = self.window()
        proxy = root.graphicsProxyWidget()
        if proxy is not None and proxy.scene() is not None:
            views = proxy.scene().views()
            if views:
                return views[0].window()
        return root

    def selection_dialog(self, title):
        dialog = QDialog(self.native_window())
        dialog.setWindowTitle(title)
        dialog.setStyleSheet('QDialog {background:#08212f;}')
        return dialog

    def select_region(self):
        if self.selection_capture is not None:
            return
        try:
            self.selection_capture = GameChatCapture()
            self.selection_deadline = time.monotonic() + 10
            self.select_btn.setEnabled(False)
            self.start_btn.setEnabled(False)
            self.status.setText('已锁定冒险岛怀旧服，正在获取窗口画面…')
            self.native_window().hide()
            self.selection_timer.start()
        except Exception as exc:
            self.status.setText('区域选择失败：' + str(exc))

    def poll_selection(self):
        try:
            frame = self.selection_capture.frame()
            if frame is None:
                if time.monotonic() > self.selection_deadline:
                    raise RuntimeError('游戏截图超时，请确认窗口已还原后重试')
                return
            target = (self.selection_capture.hwnd, self.selection_capture.size)
            self.finish_selection_capture()
            self.capture_region(frame, target)
        except Exception as exc:
            self.finish_selection_capture()
            self.status.setText('区域选择失败：' + str(exc))

    def finish_selection_capture(self):
        self.selection_timer.stop()
        if self.selection_capture is not None:
            self.selection_capture.stop()
            self.selection_capture = None
        if not QApplication.instance().closingDown():
            self.native_window().show()
        self.select_btn.setEnabled(True)
        self.start_btn.setEnabled(True)

    def capture_region(self, frame, target):
        dialog = self.selection_dialog('冒险岛怀旧服 · 拖动框选聊天区域，Esc 取消')
        box = QVBoxLayout(dialog)
        box.addWidget(label('已锁定游戏窗口，请拖动框选聊天内容。区域随窗口移动。', 'muted'))
        view = CaptureView(frame)
        scroll = QScrollArea(); scroll.setWidget(view); scroll.setWidgetResizable(False); box.addWidget(scroll)
        selected = []
        def choose(rect):
            if rect[2] >= 10 and rect[3] >= 10:
                selected.append(rect); dialog.accept()
        view.selected.connect(choose)
        dialog.resize(1000, 650)
        if dialog.exec() and selected:
            x,y,w,h = selected[0]
            self.region = (x,y,w,h)
            self.target = target
            self.status.setText(f'已锁定冒险岛怀旧服 · 区域 {x}, {y}, {w} × {h}')
            self.show_preview(white_text_image(frame[y:y+h,x:x+w], self.brightness.value(), self.tolerance.value()))
        else:
            self.status.setText('已取消区域选择，原有区域保持不变。')
        dialog.deleteLater()

    def start(self):
        if self.worker is not None: return
        if not self.region:
            self.status.setText('请先选择屏幕区域。'); return
        self.worker = ChatWorker(self.region, self.directory, self.brightness.value(), self.tolerance.value(), self.target)
        self.worker.updated.connect(self.accept_update)
        self.worker.failed.connect(lambda error: self.status.setText('监控失败：' + error))
        self.worker.finished.connect(self.finished)
        self.set_running(True); self.status.setText('正在加载本地 OCR，随后自动识别并保存…')
        self.worker.start()

    def set_running(self, running):
        for widget in (self.start_btn, self.select_btn, self.brightness, self.tolerance): widget.setEnabled(not running)
        self.stop_btn.setEnabled(running)

    def stop(self):
        if self.worker:
            self.worker.requestInterruption(); self.stop_btn.setEnabled(False)
            self.status.setText('正在停止，等待当前识别完成…')

    def finished(self):
        worker = self.worker; self.worker = None
        if worker: worker.deleteLater()
        self.set_running(False)
        if '失败' not in self.status.text(): self.status.setText('已停止；记录已保存。')

    def accept_update(self, rows, filtered):
        for row in rows: self.display(row)
        self.show_preview(filtered)
        if self.worker and not self.worker.isInterruptionRequested():
            self.status.setText(f'监控中 · 本次新增 {len(rows)} 条 · 保存到 {self.directory}')

    def show_preview(self, filtered):
        h,w = filtered.shape
        image = QImage(filtered.data,w,h,filtered.strides[0],QImage.Format.Format_Grayscale8).copy()
        self.preview.setPixmap(QPixmap.fromImage(image).scaled(900,160,Qt.AspectRatioMode.KeepAspectRatio))

    def open_directory(self):
        self.directory.mkdir(parents=True,exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory.resolve())))

    def shutdown(self):
        self.selection_timer.stop()
        if self.selection_capture is not None:
            self.selection_capture.stop()
            self.selection_capture = None
        if self.worker:
            self.worker.requestInterruption(); self.worker.wait()
