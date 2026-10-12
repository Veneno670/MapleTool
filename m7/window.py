"""独立窗口；所有操作仅通过注入的模拟 Backend。"""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout,
    QListWidget, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget)
from m7.controller import SessionController
from m7.demo import DemoBackend
from m7.polling import SnapshotPoller
from m7.theme import STYLE, label, card
from m7.preview import PreviewPanel
from m7.map_panel import MapPanel


class M7Window(QMainWindow):
    def __init__(self, backend, paths):
        super().__init__()
        self.backend = backend or DemoBackend()
        self.paths, self.latest = paths, None
        self._closed = False
        self.setWindowTitle("MapleTool M7 · 独立预览 · 模拟数据 · 未连接游戏")
        self.resize(1280, 800)
        self.setMinimumSize(1000, 680)
        self.setStyleSheet(STYLE)
        self.controller = SessionController(self.backend)
        self.poller = SnapshotPoller(self.backend)
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 20, 24, 18)
        outer.setSpacing(16)
        header = QHBoxLayout()
        brand = QVBoxLayout()
        brand.addWidget(label("MAPLETOOL  /  M7", "title"))
        brand.addWidget(label("控制台工作区 · 运行、观察与诊断", "muted"))
        header.addLayout(brand)
        header.addStretch()
        header.addWidget(label("独立预览 · 模拟数据 · 未连接游戏", "badge"))
        outer.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(20)
        side = QVBoxLayout()
        self.nav = QListWidget()
        self.nav.addItems(["01   总览", "02   感知画面", "03   地图路线", "04   配置", "05   诊断"])
        self.nav.setFixedWidth(168)
        side.addWidget(self.nav, 1)
        side.addWidget(label("演示场景", "muted"))
        self.scenario_box = QComboBox()
        for title, value in [("待机就绪", "idle"), ("正在巡逻", "running"), ("窗口缺失", "no_window"),
                             ("失去前台", "focus_lost"), ("感知过期", "stale"), ("感知异常", "error")]:
            self.scenario_box.addItem(title, value)
        side.addWidget(self.scenario_box)
        side.addWidget(label("操作仅影响模拟会话。\nM5 / M6 主程序保持独立。", "muted"))
        body.addLayout(side)
        self.pages = QStackedWidget()
        self.overview = QWidget()
        overview = QVBoxLayout(self.overview)
        overview.setContentsMargins(0, 0, 0, 0)
        overview.setSpacing(16)
        overview.addWidget(label("运行总览", "title"))
        overview.addWidget(label("在同一个工作区观察状态、路线和运行证据。以下数据均为模拟。", "muted"))
        grid = QGridLayout()
        self.metrics = {}
        for i, (key, title) in enumerate([("session", "会话状态"), ("casts", "施法次数"),
                                         ("kills", "估算击杀"), ("tick", "决策耗时")]):
            box, value = card(title, "暂无")
            self.metrics[key] = value
            grid.addWidget(box, i // 2, i % 2)
        overview.addLayout(grid)
        ready, self.ready_label = card("启动条件 · 模拟", "等待首个快照")
        self.ready_label.setObjectName("")
        overview.addWidget(ready)
        detail, self.detail_label = card("最近状态", "等待模拟操作")
        self.detail_label.setObjectName("")
        overview.addWidget(detail)
        overview.addStretch()
        self.pages.addWidget(self.overview)
        self.preview = PreviewPanel()
        self.map_panel = MapPanel()
        self.pages.addWidget(self.preview)
        self.pages.addWidget(self.map_panel)
        for title in ("配置", "诊断"):
            self.pages.addWidget(label(title + " · 模拟预览"))
        body.addWidget(self.pages, 1)
        outer.addLayout(body, 1)
        bar = QFrame()
        bar.setObjectName("card")
        controls = QVBoxLayout(bar)
        row = QHBoxLayout()
        self.allow_box = QCheckBox("允许模拟控制")
        row.addWidget(self.allow_box)
        self.strategy_box = QComboBox()
        for title, key in [("蛇形扫荡", "sweep"), ("动态巡逻", "dynamic"), ("三锚点巡逻", "three_anchor")]:
            self.strategy_box.addItem(title, key)
        row.addWidget(self.strategy_box)
        row.addStretch()
        self.start_btn = QPushButton("开始模拟")
        self.start_btn.setObjectName("primary")
        self.stop_btn = QPushButton("停止 / 取消")
        self.emergency_btn = QPushButton("急停模拟")
        self.emergency_btn.setObjectName("danger")
        for button in (self.start_btn, self.stop_btn, self.emergency_btn):
            row.addWidget(button)
        controls.addLayout(row)
        self.action_label = label("等待模拟操作", "muted")
        controls.addWidget(self.action_label)
        outer.addWidget(bar)
        self.setCentralWidget(root)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        self.scenario_box.currentIndexChanged.connect(self._scenario)
        self.allow_box.toggled.connect(self._allow)
        self.start_btn.clicked.connect(lambda: self.controller.request_start(self.strategy_box.currentData()))
        self.stop_btn.clicked.connect(self.controller.stop)
        self.emergency_btn.clicked.connect(self._emergency)
        self.controller.changed.connect(self._controls)
        self.poller.updated.connect(self.apply_snapshot)
        self.poller.failed.connect(self._error)
        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(50)
        self.tick_timer.timeout.connect(self.controller.tick)
        self.tick_timer.start()
        self.poller.start()
        self._controls()

    def _scenario(self):
        self.controller.stop()
        self.backend.set_scenario(self.scenario_box.currentData())
        self.poller.request()

    def _allow(self, enabled):
        if not enabled:
            self.controller.stop()
        self.backend.set_allowed(enabled)
        self.poller.request()

    def _emergency(self):
        self.controller.emergency_stop()
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(False)
        self.allow_box.blockSignals(False)

    def _controls(self):
        state = self.controller.state
        self.action_label.setText(self.controller.message)
        self.start_btn.setEnabled(self.latest is not None and state == "idle")
        self.strategy_box.setEnabled(state == "idle" and not (
            self.latest and self.latest.combat.get("action_running")))

    def _error(self, text):
        self.action_label.setText("数据读取失败：" + text)

    def apply_snapshot(self, snapshot):
        if self._closed:
            return
        self.latest = snapshot
        self.preview.set_frame(snapshot.frame, bool(snapshot.perception.get("stale")))
        self.map_panel.set_snapshot(snapshot)
        self.controller.observe(snapshot)
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(bool(snapshot.system.get("allowed")))
        self.allow_box.blockSignals(False)
        stats = snapshot.combat.get("stats") or {}
        self.metrics["session"].setText(snapshot.combat.get("state", "暂无"))
        self.metrics["casts"].setText(str(stats.get("casts", "暂无")))
        self.metrics["kills"].setText(str(stats.get("total_kills", "暂无")))
        tick = snapshot.combat.get("last_tick_ms")
        self.metrics["tick"].setText("暂无" if tick is None else f"{tick:.1f} ms")
        s = snapshot.system
        self.ready_label.setText("  ·  ".join(
            name + ("：就绪" if s.get(key) else "：未就绪")
            for key, name in [("window", "窗口"), ("foreground", "前台"), ("navigation_ready", "导航")]))
        self.detail_label.setText(snapshot.combat.get("stop_reason") or "模拟数据正常 · 未连接游戏")
        self._controls()

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.tick_timer.stop()
            self.controller.close()
            self.poller.close()
            self.backend.close()
        super().closeEvent(event)

