"""M7 独立控制台，布局对应用户选定的 Product Design 方案1。"""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QTimer, QSize
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout,
    QListWidget, QListWidgetItem, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget)
from m7.controller import SessionController
from m7.demo import DemoBackend
from m7.polling import SnapshotPoller
from m7.theme import STYLE, label
from m7.preview import PreviewPanel
from m7.map_panel import MapPanel
from m7.config_store import PreviewConfigStore, defaults
from m7.settings_panel import SettingsPanel
from m7.overview import OverviewPanel
from m7.diagnostics import DiagnosticsPanel, save_event_log
from m7.recording import PreviewRecorder, save_snapshot
from m7.icons import icon


class M7Window(QMainWindow):
    def __init__(self, backend, paths):
        super().__init__()
        self.config_store = PreviewConfigStore(paths)
        try:
            startup = self.config_store.load().values
        except (OSError, ValueError):
            startup = defaults()
        self.backend = backend or DemoBackend(config=startup)
        self.startup = getattr(self.backend, "config", startup)
        self.paths, self.latest = paths, None
        self._closed = False
        self._io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="M7Screenshot")
        self._shot = None
        self._io_label = "截图"
        self.setWindowTitle("MapleTool M7 · 独立预览 · 模拟数据 · 未连接游戏")
        self.resize(1280, 800)
        self.setMinimumSize(1000, 680)
        self.setStyleSheet(STYLE)
        self.controller = SessionController(self.backend)
        self.poller = SnapshotPoller(self.backend)
        self.recorder = PreviewRecorder(paths)
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(22, 18, 22, 16)
        outer.setSpacing(20)
        header = QHBoxLayout()
        header.setSpacing(18)
        header.addWidget(label("MAPLETOOL / M7", "title"))
        subtitle = label("控制台工作区  |  运行、观察与诊断", "muted")
        subtitle.setWordWrap(False)
        header.addWidget(subtitle)
        header.addStretch()
        badge = label("独立预览 · 模拟数据 · 未连接游戏", "badge")
        badge.setWordWrap(False)
        header.addWidget(badge)
        outer.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(22)
        side = QVBoxLayout()
        side.setSpacing(14)
        self.nav = QListWidget()
        self.nav.setIconSize(QSize(23, 23))
        for title, asset in [("01   总览", "home"), ("02   感知画面", "photo"),
                             ("03   地图路线", "map"), ("04   配置", "settings"), ("05   诊断", "activity")]:
            self.nav.addItem(QListWidgetItem(icon(asset), title))
        self.nav.setFixedWidth(180)
        side.addWidget(self.nav, 1)
        side.addWidget(label("演示场景", "muted"))
        self.scenario_box = QComboBox()
        for title, value in [("待机就绪", "idle"), ("正在巡逻", "running"), ("窗口缺失", "no_window"),
                             ("失去前台", "focus_lost"), ("感知过期", "stale"), ("感知异常", "error")]:
            self.scenario_box.addItem(title, value)
        if getattr(self.backend, "scenario", "idle") in getattr(self.backend, "scenarios", ()):
            self.scenario_box.setCurrentIndex(self.scenario_box.findData(self.backend.scenario))
        side.addWidget(self.scenario_box)
        side.addWidget(label("操作仅影响模拟会话。\nM5 / M6 主程序保持独立。", "muted"))
        body.addLayout(side)
        self.pages = QStackedWidget()
        self.overview = OverviewPanel()
        self.metrics = self.overview.metrics
        self.preview = PreviewPanel()
        self.map_panel = MapPanel()
        self.settings = SettingsPanel(self.config_store, self.startup)
        self.diagnostics = DiagnosticsPanel(paths)
        for page in (self.overview, self.preview, self.map_panel, self.settings, self.diagnostics):
            self.pages.addWidget(page)
        body.addWidget(self.pages, 1)
        outer.addLayout(body, 1)
        bar = QFrame()
        bar.setObjectName("card")
        controls = QVBoxLayout(bar)
        controls.setContentsMargins(16, 12, 16, 10)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.allow_box = QCheckBox("允许模拟控制")
        row.addWidget(self.allow_box)
        self.strategy_box = QComboBox()
        for title, key in [("蛇形扫荡", "sweep"), ("动态巡逻", "dynamic"), ("三锚点巡逻", "three_anchor")]:
            self.strategy_box.addItem(title, key)
        row.addWidget(self.strategy_box)
        row.addStretch()
        self.start_btn = QPushButton("开始模拟  (3s)")
        self.start_btn.setObjectName("primary")
        self.start_btn.setIcon(icon("player-play", "#122e28", 20))
        self.stop_btn = QPushButton("停止 / 取消")
        self.stop_btn.setIcon(icon("square", size=20))
        self.emergency_btn = QPushButton("急停模拟")
        self.emergency_btn.setObjectName("danger")
        self.emergency_btn.setIcon(icon("alert-triangle", "#ffc3cb", 20))
        for button in (self.start_btn, self.stop_btn, self.emergency_btn):
            button.setMinimumHeight(42)
            row.addWidget(button)
        controls.addLayout(row)
        self.action_label = label("等待模拟操作", "muted")
        controls.addWidget(self.action_label)
        outer.addWidget(bar)
        self.setCentralWidget(root)
        self.nav.currentRowChanged.connect(self._page)
        self.nav.setCurrentRow(0)
        self.overview.settings_requested.connect(lambda: self.nav.setCurrentRow(3))
        self.scenario_box.currentIndexChanged.connect(self._scenario)
        self.allow_box.toggled.connect(self._allow)
        self.start_btn.clicked.connect(lambda: self.controller.request_start(self.strategy_box.currentData()))
        self.stop_btn.clicked.connect(self._stop)
        self.emergency_btn.clicked.connect(self._emergency)
        self.controller.changed.connect(self._controls)
        self.poller.updated.connect(self.apply_snapshot)
        self.poller.failed.connect(self._error)
        self.poller.events.connect(self._events)
        self.diagnostics.shot_requested.connect(self._screenshot)
        self.diagnostics.export_requested.connect(self._export_events)
        self.diagnostics.record_requested.connect(self._record)
        self.diagnostics.record_stop_requested.connect(self.recorder.stop)
        self.diagnostics.m6_requested.connect(self._m6)
        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(50)
        self.tick_timer.timeout.connect(self._tick)
        self.tick_timer.start()
        self.poller.start()
        self._controls()

    def _page(self, index):
        self.pages.setCurrentIndex(index)
        if index == 2 and self.latest:
            self.map_panel.set_snapshot(self.latest)

    def _tick(self):
        self.controller.tick()
        if self._shot and self._shot.done():
            future, self._shot = self._shot, None
            try:
                path = future.result()
            except Exception as exc:
                self.diagnostics.message.setText(self._io_label + "失败：" + str(exc))
            else:
                self.diagnostics.message.setText("已保存模拟" + self._io_label + "：" + path.name)
        recorder = self.recorder
        self.diagnostics.record_btn.setEnabled(not recorder.running)
        self.diagnostics.record_stop_btn.setEnabled(recorder.running)
        if recorder.output:
            if recorder.running:
                text = f"录制中 · {len(recorder.frames)} 帧 / {recorder.bytes_saved/1024:.0f} KiB"
            else:
                text = f"录制结束 · {len(recorder.frames)} 帧 · 原因：{recorder.reason}"
                if recorder.error:
                    text += " · " + recorder.error
            self.diagnostics.record_info.setText(text)

    def _events(self, events):
        if not self._closed:
            self.overview.accept_events(events)
            self.diagnostics.accept_events(events)

    def _scenario(self):
        self.controller.stop()
        self.backend.set_scenario(self.scenario_box.currentData())
        self.poller.invalidate()
        self.poller.request()

    def _allow(self, enabled):
        if not enabled:
            self.controller.stop()
        self.backend.set_allowed(enabled)
        self.poller.invalidate()
        self.poller.request()

    def _stop(self):
        self.controller.stop()
        self.poller.invalidate()
        self.poller.request()

    def _emergency(self):
        self.controller.emergency_stop()
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(False)
        self.allow_box.blockSignals(False)
        self.poller.invalidate()
        self.poller.request()

    def _m6(self, state):
        if state != "idle":
            self.controller.stop()
        self.backend.simulate_m6(state)
        self.poller.invalidate()
        self.poller.request()

    def _screenshot(self):
        if self._shot is not None:
            return
        if not self.latest or self.latest.frame is None:
            self.diagnostics.message.setText("暂无模拟画面可保存")
            return
        self._io_label = "截图"
        self._shot = self._io.submit(save_snapshot, self.paths, self.latest.frame)

    def _export_events(self):
        if self._shot is None:
            self._io_label = "事件日志"
            self._shot = self._io.submit(save_event_log, self.paths, tuple(self.diagnostics.history))

    def _record(self, duration):
        try:
            self.recorder.start(duration)
            if self.latest:
                self.recorder.offer(self.latest.frame)
        except (ValueError, OSError, RuntimeError) as exc:
            self.diagnostics.record_info.setText("无法录制：" + str(exc))

    def _controls(self):
        state = self.controller.state
        self.action_label.setText(self.controller.message)
        self.start_btn.setEnabled(self.latest is not None and state == "idle")
        self.strategy_box.setEnabled(state == "idle" and not (
            self.latest and self.latest.combat.get("action_running")))
        if state == "countdown":
            self.overview.session_label.setText("即将开始模拟")
        elif state == "preparing":
            self.overview.session_label.setText("准备模拟路线")

    def _error(self, text):
        self.controller.message = "数据读取失败：" + text
        self.action_label.setText(self.controller.message)

    def apply_snapshot(self, snapshot):
        if self._closed:
            return
        self.latest = snapshot
        self.preview.set_frame(snapshot.frame, bool(snapshot.perception.get("stale")))
        if self.pages.currentIndex() == 2:
            self.map_panel.set_snapshot(snapshot)
        self.controller.observe(snapshot)
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(bool(snapshot.system.get("allowed")))
        self.allow_box.blockSignals(False)
        if snapshot.combat.get("running"):
            index = self.strategy_box.findData(snapshot.combat.get("strategy"))
            if index >= 0:
                self.strategy_box.setCurrentIndex(index)
        self.overview.set_snapshot(snapshot, self.startup)
        self.diagnostics.set_snapshot(snapshot)
        self.recorder.offer(snapshot.frame)
        self._controls()

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.tick_timer.stop()
            self.controller.close()
            self.poller.close()
            self.recorder.close()
            self._io.shutdown(wait=True, cancel_futures=True)
            self.backend.close()
        super().closeEvent(event)
