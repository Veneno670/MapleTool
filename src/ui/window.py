"""M7 独立控制台，布局对应用户选定的 Product Design 方案1。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import json
import time
from src.ui.event_mapping import CombatEvents
from PySide6.QtCore import QTimer, QSize, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout,
    QListWidget, QListWidgetItem, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget, QSlider, QTabWidget)
from src.ui.controller import SessionController
from src.ui.demo import DemoBackend
from src.ui.polling import SnapshotPoller
from src.ui.theme import STYLE, label
from src.ui.preview import PreviewPanel, anticheat_overlay
from src.ui.map_panel import MapPanel
from src.ui.config_store import PreviewConfigStore, defaults
from src.ui.settings_panel import SettingsPanel
from src.ui.overview import OverviewPanel
from src.ui.diagnostics import DiagnosticsPanel, save_event_log
from src.ui.recording import PreviewRecorder, save_snapshot
from src.ui.icons import icon
from src.ui.offline import save_case
from src.ui.tools_panel import ToolsPanel
from src.ui.patrol_store import PatrolStore
from src.ui.patrol_editor import PatrolEditor
from src.ui.anticheat_panel import AnticheatPanel, resume_text
from src.ui.render_panel import RenderRoutePanel
from src.ui.render_library import RenderLibrary


class M7Window(QMainWindow):
    def __init__(self, backend, paths, resources=None, *, render_map=None, data_root=None):
        super().__init__()
        self.combat_events = CombatEvents()
        self.resources = getattr(backend, "resources", resources)
        self.config_store = PreviewConfigStore(paths, self.resources,
            backend.config if getattr(backend, "read_only", False) else None)
        try:
            startup = self.config_store.load().values
        except (OSError, ValueError):
            startup = self.config_store.make_defaults()
        self.backend = backend or DemoBackend(config=startup, resources=self.resources)
        self.read_only = bool(getattr(self.backend, "read_only", False))
        self.startup = getattr(self.backend, "config", startup)
        self.paths, self.latest = paths, None
        # 编辑器保存到控制台正式路线目录；测试/演示传 None 时退回 M7 预览目录。
        self.data_root = data_root
        self.root_dir = Path(__file__).resolve().parents[2]
        self.render_editor = None
        self.render_map = render_map
        self.render_library = RenderLibrary(paths)
        self._route_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="M7RouteLibrary")
        self._render_future = None
        self._render_stamp = None
        self._render_watch_at = 0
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
        if self.read_only:
            badge.setText("离线回放 · 历史数据 · 未连接游戏")
            self.setWindowTitle("MapleTool M7 · 离线回放 · 历史数据")
        header.addWidget(badge)
        outer.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(22)
        side = QVBoxLayout()
        side.setSpacing(14)
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setIconSize(QSize(23, 23))
        for title, asset in [("01   总览", "home"), ("02   感知画面", "photo"),
                             ("03   地图路线", "map"), ("04   配置", "settings"), ("05   诊断", "activity"), ("06   M6 测谎", "activity"), ("07   工具记录", "settings")]:
            self.nav.addItem(QListWidgetItem(icon(asset), title))
        self.nav.setFixedWidth(180)
        side.addWidget(self.nav, 1)
        scenario_label = label("演示场景", "muted")
        side.addWidget(scenario_label)
        self.scenario_box = QComboBox()
        for title, value in [("待机就绪", "idle"), ("正在巡逻", "running"), ("窗口缺失", "no_window"),
                             ("失去前台", "focus_lost"), ("感知过期", "stale"), ("感知异常", "error")]:
            self.scenario_box.addItem(title, value)
        if getattr(self.backend, "scenario", "idle") in getattr(self.backend, "scenarios", ()):
            self.scenario_box.setCurrentIndex(self.scenario_box.findData(self.backend.scenario))
        side.addWidget(self.scenario_box)
        self.scenario_box.setEnabled(not self.read_only)
        if self.read_only:
            scenario_label.hide()
            self.scenario_box.hide()
            self.replay_play = QPushButton("播放 / 暂停")
            self.replay_play.clicked.connect(self._replay_toggle)
            side.addWidget(self.replay_play)
            self.replay_slider = QSlider(Qt.Orientation.Horizontal)
            self.replay_slider.setRange(0, int(self.backend.duration_ms))
            self.replay_slider.sliderReleased.connect(self._replay_seek)
            side.addWidget(self.replay_slider)
            self.replay_speed = QComboBox()
            for value in (.5, 1., 2., 4.):
                self.replay_speed.addItem(f"{value:g} 倍速", value)
            self.replay_speed.setCurrentIndex(1)
            self.replay_speed.currentIndexChanged.connect(lambda: self.backend.set_speed(self.replay_speed.currentData()))
            side.addWidget(self.replay_speed)
            self.replay_info = label("回放已暂停", "muted")
            side.addWidget(self.replay_info)
        side.addWidget(label("仅查看离线历史数据。\n不会启动任何会话。" if self.read_only else
                             "操作仅影响模拟会话。\nM5 / M6 主程序保持独立。", "muted"))
        body.addLayout(side)
        self.pages = QStackedWidget()
        self.overview = OverviewPanel()
        self.metrics = self.overview.metrics
        self.preview = PreviewPanel()
        self.map_panel = MapPanel()
        if isinstance(self.backend, DemoBackend):
            self.backend.patrol_store = PatrolStore(paths)
        self.patrol = PatrolEditor(self.backend)
        self.map_panel.layout().addWidget(self.patrol)
        self.map_panel.platform_clicked.connect(self.patrol.pick)
        self.patrol.pick_box.toggled.connect(lambda v: setattr(self.map_panel, "selection_enabled", v))
        self.patrol.selection_changed.connect(self._route_selection)
        self.patrol.start_requested.connect(lambda route: self.controller.request_start("sweep", route))
        self.map_workspace = QTabWidget()
        self.map_workspace.setStyleSheet("QTabWidget::pane {border:none;} QTabBar::tab {background:#172a37;color:#a5b8c8;padding:9px 18px;} QTabBar::tab:selected {background:#264a49;color:#9debd7;}")
        self.render_panel = RenderRoutePanel()
        self.map_workspace.addTab(self.map_panel, "当前会话")
        self.map_workspace.addTab(self.render_panel, "高清离线路线")
        self.render_open_btn = QPushButton("高清路线编辑")
        self.render_open_btn.setIcon(icon("map"))
        self.render_open_btn.clicked.connect(self.open_render_editor)
        self.map_panel.title_row.addWidget(self.render_open_btn)
        self.render_panel.edit_requested.connect(self.open_render_editor)
        self.render_panel.load_requested.connect(self.load_render_route)
        self.render_panel.refresh_requested.connect(self.refresh_render_catalog)
        self.render_panel.rename_requested.connect(self.rename_render_route)
        self.render_panel.delete_requested.connect(self.delete_render_route)
        self.render_panel.start_requested.connect(self.start_render_route)
        self.map_workspace.currentChanged.connect(lambda _: self._controls())
        self.settings = SettingsPanel(self.config_store, self.startup)
        self.diagnostics = DiagnosticsPanel(paths)
        self.anticheat = AnticheatPanel()
        self.tools_panel = ToolsPanel(paths)
        self.resume_banner = self.overview.resume_banner
        self.anticheat.cancel_resume_requested.connect(self._cancel_resume)
        self.anticheat.simulate_requested.connect(self._m6)
        if self.read_only:
            self.settings.setEnabled(False)
            self.settings.message.setText("离线回放使用包内配置；此页仅供查看，不保存历史配置")
            self.diagnostics.m6_box.setEnabled(False)
            self.diagnostics.m6_emit.setEnabled(False)
        for page in (self.overview, self.preview, self.map_workspace, self.settings, self.diagnostics, self.anticheat, self.tools_panel):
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
        self.diagnostics.case_requested.connect(self._export_case)
        self.diagnostics.record_requested.connect(self._record)
        self.diagnostics.record_stop_requested.connect(self.recorder.stop)
        self.diagnostics.m6_requested.connect(self._m6)
        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(50)
        self.tick_timer.timeout.connect(self._tick)
        self.tick_timer.start()
        self.poller.start()
        self.refresh_render_catalog()
        self._controls()
        if not self.read_only:
            QTimer.singleShot(0, self.restore_render_selection)

    def _route_selection(self, points):
        self.map_panel.selection = points
        if self.latest and self.pages.currentIndex() == 2:
            self.map_panel.set_snapshot(self.latest)

    def _can_edit_render(self):
        return not self._closed and not self.read_only and self._render_future is None and self.controller.state == "idle" and not (
            self.latest and (self.latest.combat.get("running") or self.latest.combat.get("action_running")))

    def open_render_editor(self):
        self.render_panel.demo.pause()
        if not self._can_edit_render():
            return
        if self.render_editor is not None:
            self.render_editor.show()
            self.render_editor.raise_()
            self.render_editor.activateWindow()
            return
        from src.ui.render_editor import RenderEditor
        selected = self.render_panel.route
        invalid = self.render_panel.invalid_identity
        if invalid and self.render_panel.saved_box.currentData() == invalid:
            selected = self.render_panel.catalog.get(invalid, selected)
        try:
            map_path = self.render_library.source(selected, self.render_map) if selected else self.render_map
        except ValueError as exc:
            self.render_panel.message.setText(str(exc))
            map_path = None
        if map_path is None and self.latest:
            candidate = Path(__file__).resolve().parents[2]/"data/maps"/str(self.latest.system.get("map_id"))/"map.json"
            if candidate.is_file():
                map_path = candidate
        editor = RenderEditor(self.paths, map_path, parent=self, return_to_main=True,
                              data_root=self.data_root)
        self.render_editor = editor
        editor.route_saved.connect(self._render_saved)
        editor.closed.connect(self._render_closed)
        if selected and editor.bundle:
            try:
                editor.restore_route(selected)
            except ValueError as exc:
                editor.status.setText("请重新选择平台：" + str(exc))
        editor.show()
        self._controls()

    def _render_saved(self, route, bundle, plan):
        editor = self.render_editor
        if editor is None or not self._can_edit_render():
            if editor:
                editor.status.setText("当前会话尚未停止，暂不能回填路线")
            return
        try:
            # Check the file that was actually saved, not the demo backend's unrelated topology.
            saved = editor.store.load(route["map_id"], route["name"])
            if json.dumps(saved, sort_keys=True) != json.dumps(route, sort_keys=True):
                raise ValueError("已保存草稿发生变化，请重新保存")
            self.render_panel.set_selection(saved, bundle, plan, editor.canvas.image)
        except (ValueError, OSError) as exc:
            editor.status.setText("返回失败：" + str(exc))
            return
        self.render_map = bundle.path
        self._remember_render_selection()
        self.refresh_render_catalog((saved["map_id"],saved["name"]))
        self.nav.setCurrentRow(2)
        self.map_workspace.setCurrentIndex(1)
        editor.close()
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh_render_catalog(self, selected=None):
        routes, errors = self.render_library.catalog()
        self.render_panel.set_catalog(routes, selected)
        if errors:
            self.render_panel.message.setText(f"有 {len(errors)} 条草稿读取提示，损坏文件已保留")
            self.render_panel.message.setToolTip("\n".join(errors))
        else:
            self.render_panel.message.setToolTip("")

    def _remember_render_selection(self):
        panel = self.render_panel
        try:
            self.render_library.remember(panel.route)
            self._render_stamp = self.render_library.stamp(panel.route, panel.bundle.path)
        except (ValueError,OSError) as exc:
            panel.message.setText("路线已选中，但重启恢复记录未保存：" + str(exc))
        self._render_watch_at = time.monotonic()+2

    def restore_render_selection(self):
        if self._closed or self.read_only or self.render_panel.route or self.render_editor:
            return
        try:
            identity = self.render_library.remembered()
            if identity:
                self.load_render_route(identity)
        except (ValueError,OSError) as exc:
            self.render_panel.message.setText("未恢复所选路线：" + str(exc))

    def load_render_route(self, identity):
        if not identity or not self._can_edit_render() or self.render_editor:
            return
        self._render_load_identity = tuple(identity)
        self._render_future = self._route_pool.submit(self.render_library.prepare, tuple(identity), self.render_map)
        self.render_panel.message.setText("正在重新校验地图、平台和闭环路线…")
        self._controls()

    def _poll_render_library(self):
        if self._render_future and self._render_future.done():
            future, self._render_future = self._render_future, None
            identity = self._render_load_identity
            try:
                route,bundle,plan,image,stamp,warning = future.result()
                if not self._can_edit_render():
                    raise ValueError("当前会话未停止，未切换路线；请停止后重试")
                if stamp != self.render_library.stamp(route,bundle.path):
                    raise ValueError("地图或草稿已变化，请重新载入")
                if image:
                    from PySide6.QtGui import QPixmap
                    image = QPixmap.fromImage(image[0]), image[1]
                self.render_panel.set_selection(route,bundle,plan,image)
                self.render_map = bundle.path
                self._remember_render_selection()
                self.refresh_render_catalog(identity)
                if warning:
                    self.render_panel.message.setText("路线校验通过 · " + warning)
                self.map_workspace.setCurrentIndex(1)
            except (ValueError,OSError,KeyError,TypeError) as exc:
                panel = self.render_panel
                active = (panel.route["map_id"],panel.route["name"]) if panel.route else None
                if active is None or active == identity:
                    panel.invalidate_selection(str(exc), identity)
                    self._render_stamp = None
                else:
                    panel.message.setText("载入失败，保留原待用路线：" + str(exc))
                    panel.invalid_identity = identity
                self.refresh_render_catalog(identity)
            self._controls()
        if (not self._render_future and self.render_panel.route and self.render_panel.plan
                and time.monotonic() >= self._render_watch_at):
            self._render_watch_at = time.monotonic()+2
            try:
                stamp = self.render_library.stamp(self.render_panel.route,self.render_panel.bundle.path)
                if stamp != self._render_stamp:
                    raise ValueError("地图、物理参数或草稿文件已变化，请重新载入校验")
            except (ValueError,OSError) as exc:
                self.render_panel.invalidate_selection(str(exc))
                self.refresh_render_catalog()

    def _catalog_revision(self, identity):
        route = self.render_panel.catalog.get(tuple(identity))
        if route is None:
            raise ValueError("路线已不在列表中，请刷新")
        return self.render_library.store.revision(route)

    def rename_render_route(self, identity, new_name):
        if not identity or not self._can_edit_render() or self.render_editor:
            return
        self._render_watch_at = 0
        self._poll_render_library()
        try:
            route = self.render_library.store.rename(*identity,new_name,self._catalog_revision(identity))
            panel = self.render_panel
            active = (panel.route["map_id"],panel.route["name"]) if panel.route else None
            if active == tuple(identity):
                if panel.plan:
                    panel.set_selection(route,panel.bundle,panel.plan,panel.canvas.image)
                else:
                    panel.route = route
                    panel.invalidate_selection("请重新载入校验", (route["map_id"],route["name"]))
                self._remember_render_selection()
            else:
                try:
                    if self.render_library.remembered() == tuple(identity):
                        self.render_library.remember(route)
                except (ValueError,OSError) as exc:
                    self.refresh_render_catalog((route["map_id"],route["name"]))
                    panel.message.setText("已重命名，但恢复记录更新失败：" + str(exc))
                    return
            self.refresh_render_catalog((route["map_id"],route["name"]))
            panel.message.setText("路线已重命名" + (" · 仍需重新校验" if active == tuple(identity) and panel.plan is None else ""))
        except (ValueError,OSError) as exc:
            self.render_panel.message.setText("未重命名：" + str(exc))

    def delete_render_route(self, identity):
        if not identity or not self._can_edit_render() or self.render_editor:
            return
        try:
            backup = self.render_library.store.delete(*identity,self._catalog_revision(identity))
            panel = self.render_panel
            active = (panel.route["map_id"],panel.route["name"]) if panel.route else None
            if active == tuple(identity) or (active is None and panel.invalid_identity == tuple(identity)):
                panel.clear_selection()
                self._render_stamp = None
            try:
                if self.render_library.remembered() == tuple(identity):
                    self.render_library.remember(None)
            except (ValueError,OSError) as exc:
                self.refresh_render_catalog()
                panel.message.setText("已删除并保留副本，但恢复记录更新失败：" + str(exc))
                return
            self.refresh_render_catalog()
            panel.message.setText("路线已删除，已保留可恢复副本")
            panel.message.setToolTip(str(backup))
        except (ValueError,OSError) as exc:
            self.render_panel.message.setText("未删除：" + str(exc))

    def start_render_route(self, name):
        """让管理员控制台按已保存的高清路线启动巡逻；原因原样显示。"""
        panel = self.render_panel
        if self.read_only:
            panel.message.setText("离线回放只读，不能启动真实巡逻")
            return
        from src.ui.bridge_client import BridgeError, start_patrol
        try:
            result = start_patrol(self.root_dir, name)
        except BridgeError as exc:
            panel.message.setText(f"未启动：{exc}")
            return
        if not result.get("running"):
            panel.message.setText(f"未启动：{result.get('stop_reason') or result}")
            return
        panel.message.setText(f"控制台已按「{name}」启动巡逻")

    def _render_closed(self):
        editor, self.render_editor = self.render_editor, None
        if editor:
            editor.deleteLater()
        if not self._closed:
            self.nav.setCurrentRow(2)
            self._controls()

    def _page(self, index):
        self.pages.setCurrentIndex(index)
        if index == 2 and self.latest:
            self.map_panel.set_snapshot(self.latest)

    def _tick(self):
        self.controller.tick()
        self._poll_render_library()
        if self.read_only:
            if not self.replay_slider.isSliderDown():
                self.replay_slider.setValue(self.backend.position_ms)
            state = "播放中" if self.backend.playing else "已暂停"
            self.replay_info.setText(f"{state} · {self.backend.position_ms/1000:.1f} / {self.backend.duration_ms/1000:.1f} 秒")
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
        if self.read_only:
            return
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
        self.render_panel.demo.reset()
        self.controller.stop()
        self.poller.invalidate()
        self.poller.request()

    def _emergency(self):
        self.render_panel.demo.reset()
        if self.render_editor:
            self.render_editor.demo.reset()
        self.controller.emergency_stop()
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(False)
        self.allow_box.blockSignals(False)
        self.poller.invalidate()
        self.poller.request()

    def _m6(self, state):
        if self.read_only:
            return
        if state != "idle" and self.controller.state in ("countdown", "preparing"):
            self.controller.cancel_pending()
        self.backend.simulate_m6(state)
        self.poller.invalidate()
        self.poller.request()

    def _cancel_resume(self):
        if self.read_only:
            return
        self.anticheat.cancel_btn.setEnabled(False)
        try:
            result = self.backend.cancel_auto_resume()
            if result.get("cancelled") is not True:
                raise RuntimeError("后端未确认取消")
        except Exception as exc:
            self.anticheat.error.setText("取消失败：" + str(exc))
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

    def _export_case(self):
        if self._shot is None and self.latest is not None:
            self._io_label = "离线回放包"
            events = [{"at_ms": 0, "timestamp": e.timestamp, "kind": e.kind, "payload": e.payload}
                      for e in self.diagnostics.history]
            self._shot = self._io.submit(save_case, self.paths, [(0, self.latest)], self.startup, events, self.resources)

    def _replay_toggle(self):
        if self.backend.playing:
            self.backend.pause()
        else:
            if self.backend.position_ms >= self.backend.duration_ms:
                self.replay_slider.setValue(0)
                self._replay_seek()
            self.backend.play()

    def _replay_seek(self):
        self.backend.seek(self.replay_slider.value())
        self.combat_events = CombatEvents()
        self.overview.clear()
        self.diagnostics.clear()
        self.diagnostics.m6_status.setText("离线回放 · 此位置暂无 M6 事件")
        self.poller.invalidate(drop_events=True)
        self.poller.request()

    def _record(self, duration):
        try:
            self.recorder.start(duration)
            if self.latest:
                self.recorder.offer(self.latest.frame)
        except (ValueError, OSError, RuntimeError) as exc:
            self.diagnostics.record_info.setText("无法录制：" + str(exc))

    def _controls(self):
        state = self.controller.state
        self.patrol.set_editable(not self.read_only and state == "idle")
        editable = self._can_edit_render()
        self.render_open_btn.setEnabled(editable)
        self.render_panel.edit_btn.setEnabled(editable)
        self.render_panel.set_manage_enabled(editable and self.render_editor is None)
        if self.render_editor:
            self.render_editor.root.setEnabled(editable)
            if not editable:
                self.render_editor.status.setText("当前会话尚未停止，高清编辑暂不可用")
        self.action_label.setText(self.controller.message)
        self.allow_box.setEnabled(not self.read_only)
        self.stop_btn.setEnabled(not self.read_only)
        self.emergency_btn.setEnabled(not self.read_only)
        self.start_btn.setEnabled(not self.read_only and self.latest is not None and state == "idle" and not self.latest.combat.get("action_running") and all(self.latest.system.get(k) for k in ("allowed", "window", "foreground", "navigation_ready")))
        if self.latest and self.latest.combat.get("action_running"):
            self.action_label.setText("正在停止… 等待动作线程退出")
        if self.read_only:
            self.action_label.setText("只读历史回放 · 使用左侧播放、暂停和进度控件")
            self.start_btn.setText("回放只读")
            if self.latest:
                self.overview.session_label.setText("历史状态：" + ("运行中" if self.latest.combat.get("running") else "已停止"))
            self.overview.caption.setText("正在查看离线记录，画面与状态不代表当前会话。")
            self.overview.readiness.setText("历史条件记录")
        self.strategy_box.setEnabled(not self.read_only and state == "idle" and not (
            self.latest and self.latest.combat.get("action_running")))
        if not self.read_only and (self.render_editor is not None or self._render_future is not None or self.map_workspace.currentIndex() == 1):
            self.start_btn.setEnabled(False)
            self.strategy_box.setEnabled(False)
            self.start_btn.setText("高清巡逻 · 未接入")
            if state == "idle":
                self.action_label.setText("高清路线为离线待用草稿；真实巡逻启动未接入")
        elif not self.read_only:
            self.start_btn.setText("开始模拟  (3s)")
        if state == "countdown":
            self.overview.session_label.setText("即将开始模拟")
        elif state == "preparing":
            self.overview.session_label.setText("准备模拟路线")

    def _error(self, text):
        if not self.read_only and self.controller.state in ("countdown", "preparing", "running"):
            self.controller.stop()
        if self.latest:
            self.apply_snapshot(replace(self.latest,
                system=dict(self.latest.system, navigation_ready=False),
                combat=self.latest.combat if self.read_only else dict(self.latest.combat, running=False, action_running=False),
                perception=dict(self.latest.perception, stale=True, error=text)))
        self.controller.message = "数据读取失败：" + text
        self.action_label.setText(self.controller.message)

    def apply_snapshot(self, snapshot):
        if self._closed:
            return
        self.latest = snapshot
        preview_frame = anticheat_overlay(snapshot.frame, snapshot.system.get("anticheat"), snapshot.system.get("m7_anticheat_frame_id"), bool(snapshot.perception.get("stale")))
        self.preview.set_frame(preview_frame, bool(snapshot.perception.get("stale")))
        if self.pages.currentIndex() == 2:
            self.map_panel.set_snapshot(snapshot)
        self.patrol.set_snapshot(snapshot)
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
        self._events(self.combat_events.consume(snapshot.combat, time.time()))
        caps = self.backend.capabilities() if hasattr(self.backend, "capabilities") else {}
        self.anticheat.set_snapshot(snapshot, caps)
        self.resume_banner.setText(("历史记录 · " if self.read_only else "") + resume_text(snapshot))
        self.recorder.offer(snapshot.frame)
        self._controls()

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.render_panel.demo.pause()
            if self.render_editor:
                self.render_editor.close()
            self._route_pool.shutdown(wait=False, cancel_futures=True)
            self.tick_timer.stop()
            self.controller.close()
            self.poller.close()
            self.recorder.close()
            self._io.shutdown(wait=True, cancel_futures=True)
            self.backend.close()
        super().closeEvent(event)
