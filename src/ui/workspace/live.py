"""Bind the approved native workspace to an injected production Backend."""
from pathlib import Path
import logging
import time
from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtWidgets import QFileDialog
from src.ui.background import DaemonExecutor
from src.ui.controller import SessionController
from src.ui.polling import SnapshotPoller, FramePoller


class WorkspaceLive(QObject):
    REMOTE_WINDOW_GRACE_S = 30.   # 与 combat.focus_resume_s 一致：超过它会话本身也会停止
    SNAPSHOT_INTERVAL_MS = 300    # 常规状态文字刷新间隔（预览画面走独立 FramePoller，不受影响）
    SNAPSHOT_LIE_INTERVAL_MS = 500  # 测谎期间放慢状态快照，减少与测谎线程/鼠标发送争抢 GIL

    def __init__(self, window, backend):
        super().__init__(window)
        self.w, self.backend = window, backend
        self.closed = False
        self.connecting = False
        self.connect_deadline = 0
        self._window_lost_at = None
        self.last_message = None
        self._sampling_failed = False
        self._metrics_at = 0.
        self._annotated_preview = False
        self.route_map = None
        self.route_rows = {}
        self.route_future = None
        self.skill_future = None
        self.pool = DaemonExecutor(max_workers=1, thread_name_prefix='M7Routes')
        self.controller = SessionController(backend, live=True)
        self.poller = SnapshotPoller(backend, daemon=True)
        # 复用 SnapshotPoller 的事件驱动回传与 250ms 超时检查，不再覆盖回 100ms + 5ms 高频轮询
        self.poller.timer.setInterval(self.SNAPSHOT_INTERVAL_MS)
        self.poller.updated.connect(self.observe)
        self.poller.events.connect(window.accept_events)
        self.poller.failed.connect(self.failed)
        self.frame_poller = None
        if callable(getattr(backend, 'preview_frame', None)):
            fps = window.settings.startup.get('preview', {}).get('fps', 15)
            self.frame_poller = FramePoller(self.read_preview, fps=fps)
            self.frame_poller.updated.connect(self.observe_frame)
            self.frame_poller.failed.connect(self.frame_failed)
            if hasattr(backend, 'snapshot_overlay'):
                backend.snapshot_overlay = False
            window.overlay.setChecked(False)
            window.overlay.toggled.connect(self.preview_mode_changed)
        self.controller.changed.connect(self.controls)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        window.allowed.toggled.connect(self.set_allowed)
        window.start_btn.clicked.connect(self.start)
        window.stop_btn.clicked.connect(lambda: self.command(self.controller.stop))
        window.disconnect_btn.clicked.connect(self.disconnect)
        window.cancel_resume_btn.clicked.connect(lambda: self.command(backend.cancel_auto_resume))
        window.routes.currentIndexChanged.connect(self.controls)
        window.preview_badge.setText('真实模式 · 等待连接')
        window.setWindowTitle('MapleTool · 真实模式')
        for btn in (window.start_btn, window.stop_btn, window.disconnect_btn):
            btn.setToolTip('')
        key = str(window.settings.startup.get('input', {}).get('emergency_key', 'F12'))
        window.disconnect_btn.setToolTip(f'停止巡逻、关闭允许控制并断开画面 · 全局急停：{key}')
        pause_key = str(window.settings.startup.get('input', {}).get('pause_key', 'F9') or '')
        window.allowed.setToolTip(
            f'任何时候按 {key} 急停：松开按键、停止巡逻并取消允许控制'
            + (f'\n巡逻中按 {pause_key} 暂停，再按一次继续' if pause_key else ''))
        window.allowed.setText(f'允许控制（{key} 急停）')
        self.timer.start()
        self.poller.start()

    def command(self, fn):
        try:
            fn()
            self.poller.invalidate()
        except Exception as exc:
            self.w.notice.setText('操作失败：' + str(exc))
            try:
                self.backend.emergency_stop('界面命令异常')
            except Exception:
                pass
        self.controls()

    def connect(self):
        self.connecting = True
        self.connect_deadline = time.monotonic() + 5
        self.w.connect_btn.setEnabled(False)
        self.w.connection_message.setText('正在查找采集画面并定位游戏窗口…')
        self.poller.request()
        self.sync_preview()

    def disconnect(self):
        """断开游戏窗口：先停止巡逻并关闭允许控制（松开按键），再停止显示画面；可随时重新连接。"""
        self.connecting = False

        def stop():
            self.controller.stop()
            self.backend.set_allowed(False)
        self.command(stop)
        self.controller.latest = None
        self.w.set_frame_source(False)
        if self.frame_poller:
            self.frame_poller.pause()
        self.w.connection_message.setText('已断开游戏窗口 · 点击「连接游戏窗口」重新连接')
        self.w.notice.setText('已断开游戏窗口，巡逻已停止、允许控制已关闭')
        self.controls()

    def set_allowed(self, value):
        self.command(lambda: self.backend.set_allowed(value))
        self.controller.latest = None
        self.controls()

    def start(self):
        if not self.w.start_btn.isEnabled():
            return
        route = self.w.routes.currentData()
        if not route:
            return
        self.command(lambda: self.controller.request_start('sweep', route))

    def observe(self, snapshot):
        self._sampling_failed = False
        w = self.w
        self.controller.observe(snapshot)
        w.diagnostics.set_snapshot(snapshot)
        w.tools.performance.set_snapshot(snapshot)
        w.allowed.blockSignals(True)
        w.allowed.setChecked(snapshot.system.get('allowed') is True)
        w.allowed.blockSignals(False)
        window = snapshot.system.get('window')
        frame_fresh = (snapshot.frame is not None and 0 <= snapshot.timestamp - snapshot.frame.timestamp <= 1.5)
        if self.connecting and window and frame_fresh:
            self.connecting = False
            w.connected = True
            w.connection_message.setText('已连接游戏窗口')
        capture = snapshot.system.get('capture')
        remote = isinstance(capture, dict) and capture.get('remote') is not None
        if w.connected and not window:
            now = time.monotonic()
            if remote and self._window_lost_at is None:
                self._window_lost_at = now
            if remote and now - self._window_lost_at < self.REMOTE_WINDOW_GRACE_S:
                w.connection_message.setText(
                    '双机：采集画面暂时中断，巡逻已暂停，等待恢复 · '
                    + (capture.get('remote') or {}).get('error', '')[:40])
            else:
                self._window_lost_at = None
                w.set_frame_source(False)
                w.connection_message.setText('游戏窗口已断开，请重新连接')
                self.command(self.controller.stop)
        elif w.connected and self._window_lost_at is not None:
            self._window_lost_at = None
            w.connection_message.setText('已连接游戏窗口')
        if w.connected and window:
            w.set_frame_source(True, snapshot, update_preview=self.frame_poller is None)
        m = snapshot.system.get('map_id')
        if m != self.route_map and self.route_future is None:
            self.refresh_routes(m)
            self.follow_map(m)
        ac = snapshot.system.get('anticheat') or {}
        lie_busy = str(ac.get('state') or 'IDLE').upper() != 'IDLE'
        target_ms = self.SNAPSHOT_LIE_INTERVAL_MS if lie_busy else self.SNAPSHOT_INTERVAL_MS
        if self.poller.timer.interval() != target_ms:
            self.poller.timer.setInterval(target_ms)
        resume = ac.get('resume') or {}
        w.resume_banner.setVisible(bool(resume.get('pending')))
        w.cancel_resume_btn.setVisible(bool(resume.get('pending')))
        seconds = resume.get('in_s')
        w.resume_banner.setText('测谎结束后按原路线恢复 · ' + (f'{seconds:.1f} 秒后尝试' if seconds is not None else '等待测谎结束'))
        w.status_fields['m6'].setText('M6：' + ('关闭' if ac.get('enabled') is False else str(ac.get('state', '未知'))))
        w.preview_badge.setText(
            '已连接 · ' + ('允许控制' if snapshot.system.get('allowed') else '未允许控制')
            if w.connected else '真实模式 · 未连接')
        if self.controller.state not in ('countdown', 'preparing'):
            from src.ui.event_mapping import stop_reason
            c = snapshot.combat
            if c.get('running') and c.get('paused') == 'focus_lost':
                from src.ui.event_mapping import focus_pause_notice
                w.notice.setText(focus_pause_notice(c))
            elif c.get('running') and c.get('paused') == 'user_pause':
                key = snapshot.system.get('pause_key') or '暂停键'
                w.notice.setText(f'巡逻已暂停（不限时长）· 再按 {key} 继续，路线进度保留')
            else:
                single = (c.get('sweep', {}).get('patrol_route') or {}).get('single')
                if c.get('running') and isinstance(single, dict):
                    from src.ui.event_mapping import anchor_line
                    w.notice.setText('巡逻运行中 · ' + anchor_line(single))
                else:
                    w.notice.setText(
                        stop_reason(c.get('stop_reason')) if c.get('stop_reason')
                        else ('巡逻运行中' if c.get('running') else '就绪 · 选择路线后开始巡逻'))
        self.controls()

    def raw_preview(self):
        return self.frame_poller is not None and not self.w.overlay.isChecked()

    def read_preview(self):
        return self.backend.annotated_frame() if self._annotated_preview else self.backend.preview_frame()

    def sync_preview(self):
        if self.frame_poller is None:
            return
        enabled = (not self.closed and
                   (self.connecting or (self.w.connected and self.w.preview.isVisible())))
        if enabled:
            self.frame_poller.resume()
        else:
            self.frame_poller.pause()

    def preview_mode_changed(self, *_):
        if self.frame_poller:
            self.frame_poller.pause()
        self._annotated_preview = self.w.overlay.isChecked()
        self.w.preview.set_frame(None, True)
        self.sync_preview()
        if not self.raw_preview() and self.w.connected and self.controller.latest:
            self.w.set_frame_source(True, self.controller.latest, update_preview=False)

    def observe_frame(self, frame):
        if self.closed or not (self.connecting or self.w.connected) or self.w.hide_frames.isChecked():
            return
        now = self.backend.clock()
        if frame is None or not 0 <= now - frame.timestamp <= 1.5:
            self.frame_failed('暂无新画面，等待采集恢复')
            return
        if self.connecting:
            self.connecting = False
            self.w.connected = True
            self.w.connection_message.setText('已连接游戏窗口')
        self.w.frames.setCurrentIndex(1)
        self.w.preview.set_frame(frame, False, update_info=False)

    def frame_failed(self, message):
        if self.closed:
            return
        self.w.preview.set_frame(None, True)
        self.w.preview.info.setText(('同帧识别画面' if self._annotated_preview else '实时画面') + '暂不可用：' + message)

    def follow_map(self, map_id):
        """识别到换图后，地图路线页跟随打开当前地图；正在编辑的未保存路线不打断。"""
        editor = self.w.editor
        if not map_id or editor is None or editor.ids():
            return
        if editor.bundle and str(editor.bundle.graph.map_id) == str(map_id):
            return
        path = self.w.root / 'data/maps' / str(map_id) / 'map.json'
        if path.is_file():
            editor.set_map(path)

    def refresh_routes(self, map_id=None):
        if self.closed or self.route_future is not None:
            return
        self.route_map = map_id or (self.controller.latest.system.get('map_id') if self.controller.latest else None)
        self.route_future = self.pool.submit(self.backend.list_patrol_routes)

    def active_route(self):
        snapshot = self.controller.latest
        if snapshot:
            route = (snapshot.combat.get('sweep', {}).get('patrol_route') or {}).get('name')
            if route:
                return route
        return self.w.routes.currentData() or '未知'

    def extract_skills(self):
        if self.skill_future is not None:
            return
        from src.bundle_parser.skill_catalog import extract
        from src.bundle_parser.maple_bundle import DEFAULT_SOURCE
        source = Path(DEFAULT_SOURCE)
        if not source.is_dir():
            chosen = QFileDialog.getExistingDirectory(self.w, '选择冒险岛 Data 资源目录（包含 WZ/Bundle 文件）')
            if not chosen:
                self.w.settings.message.setText('已取消选择游戏 Data 目录')
                return
            source = Path(chosen)
        self.skill_future = self.pool.submit(extract, source, self.w.settings.catalog.path)
        self.w.settings.extract_btn.setEnabled(False)
        self.w.settings.message.setText(f'正在从 {source} 提取职业技能…')

    def tick(self):
        self.sync_preview()
        if self.frame_poller and self.w.preview.frame is not None:
            if self.backend.clock() - self.w.preview.frame.timestamp > 1.5:
                self.frame_failed('采集已停帧')
        now = time.monotonic()
        if self.frame_poller and now - self._metrics_at >= .25:
            self._metrics_at = now
            metrics = self.w.preview.metrics()
            self.w.status_fields['fps'].setText(f"预览：{metrics['fps']} FPS")
            latency, p95 = metrics['latency_ms'], metrics['interval_p95_ms']
            details = ('采集到绘制：—' if latency is None else f'采集到绘制：{latency:.0f} ms')
            details += ('；帧间隔 P95：—' if p95 is None else f'；帧间隔 P95：{p95:.0f} ms')
            self.w.status_fields['fps'].setToolTip(details + '（应用绘制统计，不是显示器扫描输出）')
            if self.w.preview.frame is not None:
                mode = '同帧标注模式' if self._annotated_preview else '流畅实时模式'
                self.w.preview.info.setText(mode + ' · ' + details)
        if self.closed:
            return
        if self.skill_future and self.skill_future.done():
            future, self.skill_future = self.skill_future, None
            self.w.settings.extract_btn.setEnabled(True)
            try:
                result = future.result()
                settings = self.w.settings
                settings.catalog.reload()
                selected = settings.job.currentText()
                settings.job.blockSignals(True)
                settings.job.clear()
                settings.job.addItem('法师（冰，雷）')
                settings.job.addItems([name for name in settings.catalog.jobs() if name != '法师（冰，雷）'])
                settings.job.setCurrentText(selected)
                settings.job.blockSignals(False)
                settings.populate_skills()
                settings.message.setText(f"已提取 {len(result['skills'])} 个技能 · WZ 范围与实测标定分别保存")
            except Exception as exc:
                self.w.settings.message.setText('提取失败：' + str(exc))
        try:
            self.controller.tick()
        except Exception as exc:
            self.failed(str(exc))
        if self.connecting and time.monotonic() >= self.connect_deadline:
            self.connecting = False
            self.w.connection_message.setText('连接失败：未找到可用游戏窗口或尚无画面，请检查游戏后重试')
        if self.route_future and self.route_future.done():
            future, self.route_future = self.route_future, None
            try:
                rows = future.result()
                self.route_rows = {r['name']: r for r in rows}
                combo = self.w.routes
                previous = combo.currentData()
                combo.blockSignals(True)
                combo.clear()
                combo.addItem('请选择路线', None)
                executable_names = []
                for row in rows:
                    name = row['name']
                    if row.get('executable'):
                        executable_names.append(name)
                    combo.addItem(name if row.get('executable') else name + '（不可执行）', name)
                    combo.setItemData(
                        combo.count() - 1,
                        str(row.get('error') or f"{row.get('loop_seconds', '—')} 秒/圈 · 不含战斗停留"),
                        Qt.ItemDataRole.ToolTipRole,
                    )
                idx = combo.findData(previous)
                if idx <= 0 and len(executable_names) == 1:
                    idx = combo.findData(executable_names[0])
                combo.setCurrentIndex(max(0, idx))
                combo.blockSignals(False)
            except Exception as exc:
                self.w.notice.setText('读取路线失败：' + str(exc))
        self.controls()

    def controls(self, *_):
        w = self.w
        s = self.controller.latest
        if self.controller.message != self.last_message:
            self.last_message = self.controller.message
            w.notice.setText(self.last_message)
        busy = self.controller.state in ('countdown', 'preparing', 'running')
        combat = s.combat if s else {}
        system = s.system if s else {}
        ac = system.get('anticheat') or {}
        selected = w.routes.currentData()
        valid = bool(selected and self.route_rows.get(selected, {}).get('executable'))
        ready = (s is not None and w.connected and system.get('allowed') and system.get('window')
                 and system.get('navigation_ready') and not s.perception.get('stale', True)
                 and system.get('character_ready', True) and not ac.get('active') and not combat.get('action_running')
                 and not combat.get('running') and valid and not self.closed)
        outstanding = self.controller._future is not None and not self.controller._future.done()
        w.start_btn.setEnabled(bool(ready and not busy and not outstanding))
        w.allowed.setEnabled(w.connected and not self.closed)
        w.stop_btn.setEnabled(not self.closed and (busy or bool(combat.get('running')) or bool((ac.get('resume') or {}).get('pending'))))
        w.disconnect_btn.setEnabled((w.connected or self.connecting) and not self.closed)
        w.routes.setEnabled(not busy and not combat.get('running'))
        w.connect_btn.setEnabled(not self.connecting and not w.connected and not self.closed)
        if w.editor:
            w.editor.setEnabled(not (busy or combat.get('running') or combat.get('action_running')))
        if self.controller.state in ('countdown', 'preparing'):
            w.notice.setText(self.controller.message)
            w.stop_btn.setText('取消启动')
        else:
            w.stop_btn.setText('停止')
        if selected is not None and not valid:
            w.start_btn.setToolTip(str(self.route_rows.get(selected, {}).get('error') or '路线不可执行'))
        elif not ready:
            reason = ('请先连接游戏窗口' if not w.connected or not system.get('window') else
                      '请先勾选允许控制' if not system.get('allowed') else
                      '请在总览的路线下拉框选择可执行路线' if not valid else
                      '感知未就绪：' + str((s.perception if s else {}).get('error') or '画面或定位数据已过期')
                      if not s or s.perception.get('stale', True) else
                      '导航未就绪：请检查角色定位与地图数据' if not system.get('navigation_ready') else
                      '角色模板未就绪' if not system.get('character_ready', True) else
                      '测谎处理中' if ac.get('active') else '已有动作或巡逻正在运行')
            w.start_btn.setToolTip(reason)
        else:
            w.start_btn.setToolTip('')

    def failed(self, message):
        if self._sampling_failed:
            return
        self._sampling_failed = True
        logging.getLogger(__name__).warning('连接或状态采样失败：%s', message)
        self.connecting = False
        self.w.set_frame_source(False)
        if self.frame_poller:
            self.frame_poller.pause()
        self.w.connection_message.setText('连接或采样失败：' + message)
        self.controller.latest = None
        try:
            self.controller.emergency_stop('status_sampling_failed')
        except Exception:
            pass
        self.w.notice.setText('采样失效，已请求急停：' + message)
        self.controls()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        if self.frame_poller:
            self.frame_poller.close()
        try:
            self.controller.close()
        finally:
            try:
                self.poller.close()
            finally:
                self.pool.shutdown(wait=False, cancel_futures=True)
