"""Approved five-page Apple macOS HIG workspace. No production core is created by this window."""
from pathlib import Path
from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QListWidget,
    QListWidgetItem, QStackedWidget, QCheckBox, QMessageBox, QFrame, QLayout)
from src.ui.workspace.widgets import button, surface, workspace_style, DesignStack, DesignViewport
from src.ui.workspace.settings import WorkspaceSettings, read_startup
from src.ui.workspace.records import WorkspaceDiagnostics, WorkspaceTools
from src.ui.preview import PreviewPanel
from src.ui.workspace.widgets import label, heading, UpwardComboBox
from src.ui.icons import icon
from src.ui.diagnostics import SELF_STATUS_TEXTS, self_status


class WorkspaceWindow(QMainWindow):
    """Five-page Apple macOS Dark workspace, optionally bound to an injected live backend."""
    def __init__(self, paths, *, root=None, map_path=None, data_root=None, record_provider=None, backend=None, startup=None, log_directory=None):
        super().__init__()
        self.paths = paths
        self.live_binding = None
        self.backend = backend
        self.root = Path(root or Path(__file__).resolve().parents[3])
        self._closed = False
        self.editor = None
        self.map_path = map_path
        self.data_root = data_root
        self.latest = None
        self.connected = False
        self._page_index = 0
        self.setWindowTitle('MapleTool · 界面预览')
        self.setFixedSize(1280, 800)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.workspace_theme = workspace_style(paths)
        self.setStyleSheet(self.workspace_theme)
        central = QWidget()
        central.setObjectName('workspace')
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QFrame()
        top.setObjectName('topbar')
        top.setFixedHeight(56)
        header = QHBoxLayout(top)
        header.setContentsMargins(20, 0, 20, 0)
        header.setSpacing(16)
        brand = label('', 'section')
        self.brand = brand
        brand.setTextFormat(Qt.TextFormat.RichText)
        brand.setText('Maple<span style="color:#0A84FF">Tool</span>')
        brand.setStyleSheet('font-size:19px;font-weight:600;letter-spacing:-0.2px;')
        header.addWidget(brand)
        self.header_page = label('总览', 'section')
        self.header_page.setStyleSheet('font-size:15px;color:#EBEBF0;')
        self.header_page.setWordWrap(False)
        header.addWidget(self.header_page)
        self.header_description = label('双机控制台 · 实时观测与执行', 'muted')
        self.header_description.setWordWrap(False)
        header.addWidget(self.header_description)
        header.addStretch(1)
        self.preview_badge = label('界面预览 · 后端未接入', 'badge')
        self.preview_badge.setWordWrap(False)
        header.addWidget(self.preview_badge)
        from datetime import datetime
        from src.common.profiles import BEIJING
        self.header_date = label(datetime.now(BEIJING).date().isoformat(), 'muted')
        self.header_date.setWordWrap(False)
        header.addWidget(self.header_date)
        outer.addWidget(top)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 16, 0)
        body.setSpacing(16)
        self.sidebar = QFrame()
        self.sidebar.setObjectName('sidebar')
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(8, 14, 0, 0)
        self.sidebar.setFixedWidth(160)
        self.nav = QListWidget()
        self.nav.setObjectName('navigation')
        self.nav.setFixedWidth(150)
        self.nav.setIconSize(QSize(20, 20))
        for name, asset in [('总览', 'home'), ('地图路线', 'map'), ('配置', 'settings'), ('诊断', 'activity'), ('工具记录', 'file-text')]:
            self.nav.addItem(QListWidgetItem(icon(asset, color='#98989D'), name))
        side.addWidget(self.nav)
        body.addWidget(self.sidebar)

        self.pages = DesignStack()
        self.pages.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.pages.setMinimumSize(1088, 712)
        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(0, 14, 0, 18)
        self.content_scroll = DesignViewport(self.pages)
        self.content_layout.addWidget(self.content_scroll)
        body.addWidget(content, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(central)

        self.overview = self.make_overview()
        self.pages.addWidget(self.overview)
        self.footer = QFrame()
        self.footer.setObjectName('footer')
        self.footer.setStyleSheet('QFrame#footer {background:#1B1B1E; border-top:1px solid #2C2C31;}')
        self.footer.setFixedHeight(32)
        foot = QHBoxLayout(self.footer)
        foot.setContentsMargins(20, 0, 20, 0)
        foot.addWidget(self.notice)
        foot.addStretch()
        footer_brand = label('MapleTool　·　界面预览', 'muted')
        footer_brand.setWordWrap(False)
        foot.addWidget(footer_brand)
        outer.addWidget(self.footer)

        self.map_page = QWidget()
        self.map_layout = QVBoxLayout(self.map_page)
        self.map_layout.setContentsMargins(0, 0, 0, 0)
        self.map_layout.setSpacing(10)
        self.map_layout.addLayout(heading('地图路线', '编辑单平台与双平台巡逻路线，支持定点吃花、补刀追怪与离线演示'))
        self.pages.addWidget(self.map_page)
        try:
            startup = read_startup(self.root) if startup is None else startup
        except (OSError, ValueError) as exc:
            startup = {}
            self.connection_message.setText('配置读取失败：' + str(exc))
        from src.ui.live_config import LiveConfigStore
        self.settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(self.root, startup=startup) if backend is not None else None)
        self.pages.addWidget(self.settings)
        self.diagnostics = WorkspaceDiagnostics(paths, log_directory=log_directory)
        self.pages.addWidget(self.diagnostics)
        self.record_store = None
        if backend is not None and record_provider is None:
            from src.ui.lie_records import LieRecords
            try:
                self.record_store = LieRecords(paths.logs_dir / 'lie-detector-records.json')
                record_provider = self.record_store.list
            except (OSError, ValueError) as exc:
                message = '测谎记录读取失败，原文件保留：' + str(exc)
                self.notice.setText(message)

                def unavailable_record_source(message=message):
                    raise ValueError(message)
                record_provider = unavailable_record_source
        self.tools = WorkspaceTools(paths, record_provider, settings_panel=self.settings.lie_panel,
                                    config_store=self.settings.store, startup=startup)
        self.pages.addWidget(self.tools)
        self.nav.currentRowChanged.connect(self.change_page)
        self.nav.setCurrentRow(0)
        self.refresh_routes()
        if backend is not None:
            from src.ui.workspace.live import WorkspaceLive
            self.live_binding = WorkspaceLive(self, backend)
            footer_brand.setText('MapleTool　·　真实模式')
            self.settings.capture_requested.connect(self.capture_templates)
            self.settings.extract_requested.connect(self.live_binding.extract_skills)

    def make_overview(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        row = QHBoxLayout()
        row.setSpacing(12)
        overview_title = label('实时游戏画面', 'title')
        overview_title.setStyleSheet('font-size:20px;')
        overview_title.setWordWrap(False)
        row.addWidget(overview_title)
        self.overlay = QCheckBox('同帧识别标注')
        self.overlay.setChecked(True)
        row.addWidget(self.overlay)
        row.addStretch()
        self.overlay.setToolTip('勾选后随识别结果刷新；取消勾选显示独立刷新的实时原图')
        self.status = label('未连接', 'muted')
        self.status.setWordWrap(False)
        self.status_fields = {}
        for key, asset, title in [('connection', 'circle-filled', '未连接'), ('self', 'user', '人物：—'),
                                  ('map', 'map-pin', '地图：—'), ('m6', 'activity', 'M6：—'),
                                  ('fps', 'device-desktop', '采集：—'), ('laps', 'refresh', '总圈数：—')]:
            if key != 'connection':
                separator = QFrame()
                separator.setFixedSize(1, 26)
                separator.setStyleSheet('background:#2F2F35;')
                row.addWidget(separator)
            block = QWidget()
            br = QHBoxLayout(block)
            br.setContentsMargins(8, 0, 8, 0)
            br.setSpacing(6)
            glyph = label('')
            glyph_color = '#0A84FF' if key == 'm6' else '#98989D'
            glyph.setPixmap(icon(asset, color=glyph_color, size=18).pixmap(18, 18))
            br.addWidget(glyph)
            value = self.status if key == 'connection' else label(title, 'muted')
            value.setWordWrap(False)
            br.addWidget(value)
            self.status_fields[key] = value
            row.addWidget(block)
            if key == 'connection':
                self.conn_glyph = glyph
                self.conn_glyphs = {
                    'off': icon('circle-filled', color='#636366', size=14).pixmap(14, 14),
                    'ok': icon('circle-filled', color='#30D158', size=14).pixmap(14, 14),
                    'warn': icon('circle-filled', color='#FF9F0A', size=14).pixmap(14, 14),
                }
                self.conn_glyph.setPixmap(self.conn_glyphs['off'])
            if key == 'self':
                self.self_glyph = glyph
                self.self_glyphs = {tone: icon('user', color=color, size=18).pixmap(18, 18)
                                    for tone, color in (('ok', '#30D158'), ('warn', '#FF9F0A'), ('idle', '#98989D'))}
                self._self_width = None
                value.setToolTip('人物识别：暂无数据')
        layout.addLayout(row)

        legend = QHBoxLayout()
        for text, color in [('青色：人物', '#64D2FF'), ('绿色：怪物', '#30D158'), ('紫色：攻击范围', '#BF5AF2')]:
            dot = label('')
            dot.setPixmap(icon('square-filled', color=color, size=14).pixmap(14, 14))
            legend.addWidget(dot)
            item = label(text, 'muted')
            legend.addWidget(item)
            legend.addSpacing(12)
        legend.addStretch()
        layout.addLayout(legend)

        self.resume_banner = label('', 'badge')
        self.resume_banner.hide()
        layout.addWidget(self.resume_banner)
        self.cancel_resume_btn = button('取消本次恢复')
        self.cancel_resume_btn.hide()
        layout.addWidget(self.cancel_resume_btn)

        self.frames = QStackedWidget()
        empty, el = surface()
        el.addStretch()
        monitor = label('')
        monitor.setPixmap(icon('device-desktop', color='#636366', size=68).pixmap(68, 68))
        monitor.setFixedHeight(80)
        monitor.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(monitor)
        text = label('尚未连接游戏画面', 'title')
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(text)
        self.connection_message = label('点击下方「连接游戏窗口」后显示 HDMI 采集画面', 'muted')
        self.connection_message.setStyleSheet('font-size:13px;')
        self.connection_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.connection_message)
        el.addStretch()
        self.frames.addWidget(empty)

        self.preview = PreviewPanel()
        for i in range(3):
            item = self.preview.layout().itemAt(i)
            if item.widget():
                item.widget().hide()
            elif item.layout():
                for j in range(item.layout().count()):
                    child = item.layout().itemAt(j).widget()
                    if child:
                        child.hide()
        self.frames.addWidget(self.preview)
        layout.addWidget(self.frames, 1)

        self.hidden_frames, hl = surface()
        hl.addStretch()
        glyph = label('')
        glyph.setPixmap(icon('eye-off', color='#636366', size=58).pixmap(58, 58))
        glyph.setFixedHeight(70)
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(glyph)
        text = label('实时游戏画面已隐藏', 'title')
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(text)
        hint = label('巡逻与识别照常运行；隐藏期间暂停画面拉取。取消勾选下方「隐藏画面」即可恢复。', 'muted')
        hint.setStyleSheet('font-size:13px;')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(hint)
        hl.addStretch()
        self.hidden_frames.hide()
        layout.addWidget(self.hidden_frames, 1)

        self.overlay.toggled.connect(self.preview.set_overlay)
        bar, bl = surface()
        bl.setContentsMargins(16, 10, 16, 10)
        controls = QHBoxLayout()
        controls.setSpacing(12)
        route_label = label('路线')
        route_label.setWordWrap(False)
        controls.addWidget(route_label)
        self.routes = UpwardComboBox()
        self.routes.setMaxVisibleItems(10)
        self.routes.setMinimumWidth(185)
        self.routes.setMaximumWidth(210)
        controls.addWidget(self.routes)
        self.allowed = QCheckBox('允许控制')
        self.allowed.setEnabled(False)
        controls.addWidget(self.allowed)
        self.hide_frames = QCheckBox('隐藏画面')
        self.hide_frames.setToolTip('隐藏总览里的实时游戏画面并停止刷新，不影响巡逻与识别')
        self.hide_frames.toggled.connect(self.set_frames_hidden)
        controls.addWidget(self.hide_frames)
        controls.addStretch()
        self.connect_btn = button('连接游戏窗口', self.connect_game, 'device-desktop')
        self.connect_btn.setObjectName('outline')
        controls.addWidget(self.connect_btn)
        self.start_btn = button('开始巡逻', asset='player-play', primary=True)
        self.stop_btn = button('停止', asset='square')
        self.disconnect_btn = button('断开游戏窗口', asset='x')
        self.disconnect_btn.setObjectName('outline')
        for b in (self.start_btn, self.stop_btn, self.disconnect_btn):
            b.setEnabled(False)
            b.setToolTip('真实控制将在宿主接入后启用')
            controls.addWidget(b)
        for b in (self.connect_btn, self.start_btn, self.stop_btn, self.disconnect_btn):
            b.setMinimumWidth(108 if b not in (self.connect_btn, self.disconnect_btn) else 142)
        bl.addLayout(controls)
        layout.addWidget(bar)
        self.notice = label('就绪 · 等待连接游戏窗口', 'muted')
        self.notice.setWordWrap(False)
        return w

    def set_frames_hidden(self, hidden):
        self.frames.setVisible(not hidden)
        self.hidden_frames.setVisible(hidden)
        self.overlay.setEnabled(not hidden)
        if self.live_binding:
            self.live_binding.sync_preview()
        if hidden:
            self.preview.set_frame(None, True)
        elif self.connected and self.latest is not None and not (self.live_binding and self.live_binding.frame_poller):
            self.set_frame_source(True, self.latest)

    def connect_game(self):
        if self.live_binding:
            self.live_binding.connect()
            return
        self.connected = False
        self.frames.setCurrentIndex(0)
        self.connection_message.setText('真实游戏连接尚未接入，请等待宿主接入完成。')
        self.notice.setText('当前为界面预览，未连接游戏，也未发送控制命令。')

    def set_frame_source(self, connected, snapshot=None, *, update_preview=True):
        """Read-only host boundary; connection ownership remains with the host."""
        self.connected = bool(connected)
        self.latest = snapshot if connected else None
        if not connected or snapshot is None:
            self.preview.set_frame(None, True)
            self.frames.setCurrentIndex(0)
            if self.editor:
                self.editor.setEnabled(True)
            self.status.setText('未连接')
            self.conn_glyph.setPixmap(self.conn_glyphs['off'])
            for key, title in [('map', '地图：—'), ('m6', 'M6：—'), ('fps', '采集：—'), ('laps', '总圈数：—')]:
                self.status_fields[key].setText(title)
            self.set_self_status(None)
            return
        stale = bool(snapshot.perception.get('stale')) or (snapshot.frame is not None and snapshot.timestamp - snapshot.frame.timestamp > 1.5)
        if update_preview and not self.hide_frames.isChecked():
            self.preview.set_frame(snapshot.frame, stale)
            self.preview.info.setText('感知过期 · 历史画面' if stale else '同帧标注模式 · 画面与标注严格对应')
        self.frames.setCurrentIndex(1)
        s = snapshot.system
        c = snapshot.combat
        paused = {'focus_lost': '画面中断 · 已暂停',
                  'user_pause': f"已暂停 · 按 {s.get('pause_key') or '暂停键'} 继续"}.get(c.get('paused'), '测谎确认')
        recovery = c.get('recovery') or {}
        running = '巡逻中'
        if c.get('state') == 'running' and recovery.get('state') == 'active':
            running = '脱困中：' + str(recovery.get('step_text') or '处理异常')
        state_key = c.get('state')
        self.status.setText({'idle': '待机', 'running': running, 'paused': paused, 'stopped': '已停止', 'emergency': '已急停'}.get(state_key, str(state_key or '未知')))
        self.conn_glyph.setPixmap(self.conn_glyphs['warn' if state_key in ('paused', 'emergency') else 'ok'])
        self.status_fields['map'].setText('地图：' + str(s.get('map_id', '—')))
        self.set_self_status(snapshot.perception.get('self'), stale,
                             missing_s=snapshot.perception.get('character_missing_s', 0.0))
        if not (self.live_binding and self.live_binding.frame_poller):
            self.status_fields['fps'].setText('采集：' + ('—' if s.get('capture_fps') is None else str(s['capture_fps'])) + ' FPS')
        self.status_fields['laps'].setText('总圈数：' + str(c.get('sweep', {}).get('laps', '—')))
        self.diagnostics.set_snapshot(snapshot)
        if self.editor:
            self.editor.setEnabled(not (c.get('running') or c.get('action_running')))

    def set_self_status(self, state, stale=False, *, missing_s=0.0):
        char_name = ''
        if hasattr(self, 'settings') and self.settings is not None:
            char_name = str((self.settings.startup.get('character') or {}).get('name') or '')
        text, tone, tip = self_status(state, stale, missing_s=missing_s, character_name=char_name)
        value = self.status_fields['self']
        value.ensurePolished()
        candidates = (*SELF_STATUS_TEXTS, f'人物：未找到「{char_name}」' if char_name else '人物：未找到当前角色')
        width = max(value.fontMetrics().horizontalAdvance(t) for t in candidates) + 6
        if width != self._self_width:
            self._self_width = width
            value.setFixedWidth(width)
        value.setText(text)
        value.setToolTip(tip)
        value.setStyleSheet('color:#FF9F0A;' if tone == 'warn' else 'color:#30D158;' if tone == 'ok' else 'color:#98989D;')
        self.self_glyph.setPixmap(self.self_glyphs[tone])

    def accept_events(self, events):
        self.diagnostics.accept_events(events)
        if self.record_store:
            s = self.live_binding.controller.latest if self.live_binding else self.latest
            context = {'character': self.settings.startup.get('character', {}).get('name', '林皇'),
                       'map_id': str(s.system.get('map_id', '未知')) if s else '未知',
                       'route': self.live_binding.active_route() if self.live_binding else '未知',
                       'auto_resume': self.settings.startup.get('anticheat', {}).get('auto_resume', True),
                       'was_patrolling': bool(s and (s.combat.get('running') or (s.system.get('anticheat', {}).get('resume') or {}).get('pending')))}
            try:
                self.record_store.accept(events, context)
                if self.tools.isVisible() and self.tools.stack.currentIndex() == 1:
                    self.tools.refresh()
            except (OSError, ValueError) as exc:
                self.notice.setText('测谎记录保存失败：' + str(exc))

    def capture_templates(self, name):
        if not self.connected or not self.latest or self.latest.frame is None:
            self.settings.message.setText('请先在总览连接游戏窗口，再截取角色模板')
            return
        if self.latest.combat.get('running') or self.latest.combat.get('action_running'):
            self.settings.message.setText('请先停止巡逻，再截取角色模板')
            return
        if self.latest.perception.get('age_s', 0) > 1.5:
            self.settings.message.setText('当前画面已过期，请等待新画面')
            return
        from src.common.profiles import character_name
        from src.ui.template_capture import TemplateCapture
        from PySide6.QtWidgets import QDialog
        try:
            name = character_name(name)
            dialog = TemplateCapture(self, self.settings.store.profiles, name, self.latest.frame.image)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.settings.store.observe_profile(name)
                self.settings.message.setText('角色模板已保存 · 保存角色配置并重启后生效')
        except (OSError, ValueError) as exc:
            self.settings.message.setText('截取失败：' + str(exc))

    def ensure_editor(self):
        if self.editor:
            return
        from src.ui.workspace.routes import WorkspaceRouteEditor
        path = self.map_path
        if path is None:
            cfg = self.settings.startup
            current = self.latest.system.get('map_id') if self.latest else None
            candidate = self.root / 'data/maps' / str(current or cfg.get('bot', {}).get('map_id', '103010000')) / 'map.json'
            if candidate.is_file():
                path = candidate
        self.editor = WorkspaceRouteEditor(self.paths, path, parent=self, data_root=self.data_root,
                                           startup=self.settings.startup if self.backend is not None else None)
        self.editor.route_saved.connect(lambda *_: self.refresh_routes())
        self.editor.route_deleted.connect(lambda *_: self.refresh_routes())
        self.map_layout.addWidget(self.editor, 1)
        QTimer.singleShot(0, self.editor.canvas.fit)
        if self.latest:
            self.editor.setEnabled(not (self.latest.combat.get('running') or self.latest.combat.get('action_running')))

    def refresh_routes(self):
        if self.live_binding:
            self.live_binding.refresh_routes()
            return
        if self.backend is not None:
            return
        previous = self.routes.currentData()
        self.routes.clear()
        self.routes.addItem('请选择路线', None)
        if self.data_root:
            for path in sorted(Path(self.data_root).glob('*/patrol_routes/*.json')):
                self.routes.addItem(f'{path.parent.parent.name} · {path.stem}', str(path))
        self.routes.setCurrentIndex(max(0, self.routes.findData(previous)))

    def confirm_leave(self):
        if not self.settings.dirty:
            return True
        result = QMessageBox.question(
            self, '未保存的配置',
            '配置有未保存修改，是否保存？重启后生效。' if self.backend is not None else '配置有未保存修改，是否保存草稿？',
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
        if result == QMessageBox.StandardButton.Cancel:
            return False
        if result == QMessageBox.StandardButton.Save:
            self.settings.save()
            return not self.settings.dirty
        self.settings.discard()
        return True

    def change_page(self, index):
        if self._page_index in (2, 4) and index != self._page_index and not self.confirm_leave():
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(self._page_index)
            self.nav.blockSignals(False)
            return
        if self.editor and index != 1:
            self.editor.demo.pause()
        if index == 1:
            try:
                self.ensure_editor()
            except (OSError, ValueError) as exc:
                self.map_layout.addWidget(label('地图载入失败：' + str(exc), 'muted'))
        self._page_index = index
        self.pages.setCurrentIndex(index)
        self.footer.setVisible(index == 0)
        self.content_layout.setContentsMargins(0, 14, 0, 12 if index == 0 else 18)
        self.pages.setMinimumHeight(686 if index == 0 else 712)
        QTimer.singleShot(0, self.content_scroll, self.content_scroll.fit_design)
        self.centralWidget().setStyleSheet('QWidget#workspace {background:#161618;}')
        self.pages.setObjectName('designPages')
        self.pages.setStyleSheet(self.workspace_theme + 'QStackedWidget#designPages {background:#161618;}')
        self.header_date.setVisible(index in (3, 4))
        self.preview_badge.setStyleSheet(
            'font-size:12px;padding:3px 10px;min-height:20px;max-height:20px;'
            if index in (3, 4)
            else 'font-size:12px;background:#16293D;color:#64D2FF;border:1px solid #244568;border-radius:10px;padding:3px 10px;min-height:20px;max-height:20px;'
        )
        self.brand.setStyleSheet('font-size:19px;font-weight:600;')
        for i, asset in enumerate(('home', 'map', 'settings', 'activity', 'file-text')):
            self.nav.item(i).setIcon(icon(asset, color='#0A84FF' if i == index else '#98989D'))
        self.header_page.setText('·  ' + self.nav.item(index).text())
        self.header_page.setVisible(index in (1, 2))
        self.header_description.setVisible(index in (0, 1, 2))
        self.header_description.setText([
            '双机控制台 · 实时观测与执行',
            '离线地图路线编辑 · 单台定点 / 双台闭环 · 预览与保存',
            '个性化角色与硬件通知配置，保存后重启生效',
            '运行日志 · 链路性能',
            '运行记录与辅助工具',
        ][index])

    def closeEvent(self, event):
        if self._closed:
            return super().closeEvent(event)
        if not self.confirm_leave():
            event.ignore()
            return
        self.close_live()
        if self.editor:
            self.editor.close()
        self._closed = True
        super().closeEvent(event)

    def close_live(self):
        self.diagnostics.close_history()
        self.settings.stop_sound_preview()
        if self.live_binding:
            self.live_binding.close()
