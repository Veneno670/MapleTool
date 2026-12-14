"""Selected map-route Apple macOS HIG design, reusing the existing planner and persistence."""
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QMenu, QScrollArea, QFrame
from src.ui.render.editor import RenderEditor
from src.ui.workspace.widgets import label, button, surface, divider, DisclosureButton
from src.ui.icons import icon


class WorkspaceRouteEditor(RenderEditor):
    def __init__(self, paths, map_path=None, *, parent=None, data_root=None, startup=None):
        super().__init__(paths, map_path, parent=parent, data_root=data_root, embedded=True, startup=startup)
        self.setStyleSheet('')
        self.legacy_root = self.takeCentralWidget()
        self.legacy_root.setParent(self)
        self.legacy_root.hide()
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        self.setCentralWidget(root)

        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(label('地图'))
        self.map_value = QLineEdit()
        self.map_value.setReadOnly(True)
        self.map_value.setMaximumWidth(205)
        self.map_value.setObjectName('mapValue')
        self.map_value.setStyleSheet('border-color:#0A84FF;color:#F5F5F7;font-weight:500;')
        top.addSpacing(8)
        top.addWidget(self.map_value, 1)
        self.map_id_edit.setFixedWidth(240)
        top.addWidget(self.map_id_edit, 1)
        top.addWidget(self.import_btn)
        top.addStretch()
        open_button = button('打开地图…', self.open_map, 'folder-open')
        open_button.setFixedWidth(135)
        top.addWidget(open_button)
        more = button('更多')
        more.setFixedWidth(110)
        menu = QMenu(more)
        menu.addAction('打开 Render…', self.open_render)
        menu.addAction('重置离线演示', self.demo.reset)
        menu.addAction('下一步动作', self.demo.step)
        more.setMenu(menu)
        top.addWidget(more)
        outer.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(12)
        left, ll = surface()
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(10)
        modes = QHBoxLayout()
        modes.setSpacing(10)
        modes.addWidget(label('巡逻模式', 'section'))
        for i, asset in [(0, 'square'), (1, 'repeat')]:
            b = self.group.button(i)
            b.setIcon(icon(asset))
            b.setMinimumWidth(95 if i == 0 else 125)
            modes.addWidget(b)
        self.helper.setText('点击选择整个平台，按顺序规划巡逻范围')
        modes.addWidget(self.helper, 1)
        ll.addLayout(modes)
        self.canvas.workspace_checker = True
        self.canvas.avoid_caption_overlap = True
        self.canvas.setStyleSheet('border:1px solid #323238; border-radius:10px; background:#141417;')
        ll.addWidget(self.canvas, 1)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        for title_text, factor in [('−', 1 / 1.2), ('+', 1.2)]:
            b = button(title_text, lambda _, v=factor: self.canvas.zoom(v))
            b.setFixedWidth(36)
            toolbar.addWidget(b)
        toolbar.addWidget(button('适应窗口', self.canvas.fit))
        self.demo.speed.setFixedWidth(70)
        toolbar.addWidget(self.demo.speed)
        self.demo.loop.setChecked(True)
        toolbar.addWidget(self.demo.loop)
        toolbar.addWidget(label('滚轮缩放 · 拖动画布 · 点击平台选择', 'muted'), 1)
        self.demo_button = button('离线演示', self.demo.toggle, 'player-play')
        self.demo_button.setObjectName('outline')
        toolbar.addWidget(self.demo_button)
        ll.addLayout(toolbar)
        body.addWidget(left, 1)

        right, frame = surface()
        right.setFixedWidth(290)
        frame.setSpacing(6)
        inner = QWidget()
        rl = QVBoxLayout(inner)
        rl.setContentsMargins(0, 0, 14, 0)
        rl.setSpacing(6)
        self.inspector_scroll = QScrollArea()
        self.inspector_scroll.setWidgetResizable(True)
        self.inspector_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inspector_scroll.setWidget(inner)
        frame.addWidget(self.inspector_scroll, 1)
        rl.addWidget(label('路线设置', 'section'))
        rl.addWidget(label('保存的路线', 'muted'))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.saved_routes, 1)
        row.addWidget(button('载入', self.load_saved))
        row.addWidget(self.delete_saved_btn)
        rl.addLayout(row)
        rl.addWidget(label('路线名称', 'muted'))
        rl.addWidget(self.name)

        selected = QHBoxLayout()
        self.selection_count = label('已选平台　0 个', 'muted')
        selected.addWidget(self.selection_count, 1)
        clear_button = button('清空列表', self.clear)
        clear_button.setStyleSheet('font-size:12px;padding:3px 10px;min-height:20px;')
        selected.addWidget(clear_button)
        rl.addLayout(selected)
        self.selection.setObjectName('platforms')
        self.selection.setSpacing(0)
        self.selection.setFixedHeight(168)
        self.selection.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.selection.setResizeMode(self.selection.ResizeMode.Adjust)
        rl.addWidget(self.selection, 1)

        # 单平台参数面板 & 双平台战斗吃花面板都挂入右侧滚动检查器
        self.anchor_panel.setParent(None)
        rl.addWidget(self.anchor_panel)
        self.multi_combat_panel.setParent(None)
        rl.addWidget(self.multi_combat_panel)
        rl.addWidget(divider())

        def detail_row(title_str):
            r_box = QHBoxLayout()
            r_box.setSpacing(12)
            key = label(title_str, 'muted')
            key.setFixedWidth(66)
            r_box.addWidget(key)
            rl.addLayout(r_box)
            return r_box

        row = detail_row('路线方向')
        self.direction = label('—')
        self.direction.setStyleSheet('font-size:13px;font-weight:600;')
        row.addWidget(self.direction, 1)
        row = detail_row('路线状态')
        self.state_dot = label('')
        self.state_dot.setFixedWidth(18)
        row.addWidget(self.state_dot)
        self.route_state = label('待生成')
        row.addWidget(self.route_state, 1)
        row = detail_row('预计时间')
        self.duration_key = row.itemAt(0).widget()
        self.duration = label('—')
        row.addWidget(self.duration, 1)
        note = label('不含战斗停留时间', 'muted')
        note.setContentsMargins(78, 0, 0, 0)
        rl.addWidget(note)
        self.duration_note = note
        self.actions_fold = DisclosureButton('逐段动作')
        self.actions_fold.setCheckable(True)
        rl.addWidget(self.actions_fold)
        self.actions.setMaximumHeight(155)
        rl.addWidget(self.actions)
        self.actions.hide()
        self.actions_fold.toggled.connect(self.actions.setVisible)
        self.guard_fold = DisclosureButton('防击落设置')
        self.guard_fold.setCheckable(True)
        rl.addWidget(self.guard_fold)
        self.guard_note = label('按现有路线规划结果显示；掉落回归仍需实测。', 'muted')
        self.guard_note.hide()
        rl.addWidget(self.guard_note)
        self.guard_fold.toggled.connect(self.guard_note.setVisible)
        rl.addStretch()

        row = QHBoxLayout()
        self.generate_btn.setText('生成路线')
        self.generate_btn.setIcon(icon('player-play'))
        self.save_btn.setObjectName('primary')
        for b in (self.generate_btn, self.save_btn):
            b.setStyleSheet('min-height:28px;')
        row.addWidget(self.generate_btn, 1)
        row.addWidget(self.save_btn, 1)
        frame.addLayout(row)
        self.feedback = label('', 'muted')
        self.feedback.hide()
        frame.addWidget(self.feedback)
        body.addWidget(right)
        outer.addLayout(body, 1)
        self._presentation_ready = True
        if parent is not None:
            # 工作区地图页默认从最常用的「单平台」开始
            self.group.button(0).setChecked(True)
            self.mode_changed()
        else:
            self.sync_presentation()

    def invalidate(self, *args):
        super().invalidate(*args)
        if getattr(self, '_presentation_ready', False):
            self.sync_presentation()

    def accept_plan(self, plan):
        super().accept_plan(plan)
        if getattr(self, '_presentation_ready', False):
            self.sync_presentation()

    def apply_mode_ui(self):
        super().apply_mode_ui()
        if getattr(self, '_presentation_ready', False):
            self.generate_btn.show()
            self.sync_presentation()

    def poll(self):
        super().poll()
        if getattr(self, '_presentation_ready', False):
            self.demo_button.setEnabled(self.demo.timeline is not None)
            self.demo_button.setText('暂停演示' if self.demo.playing else '离线演示')
            message = self.status.text()
            important = any(word in message for word in ('失败', '错误', '正在', '必须', '变化', '不可达', '保存到', '删除'))
            self.feedback.setText(message)
            self.feedback.setVisible(important)
            self.map_value.setText(str(self.bundle.graph.map_id) if self.bundle else '')

    def remove_platform(self, pid):
        ids = self.ids()
        if pid in ids:
            self.selection.takeItem(ids.index(pid))
            self.invalidate()

    def sync_presentation(self):
        ids = self.ids()
        self.selection_count.setText(f'已选平台　{len(ids)} 个')
        for i, pid in enumerate(ids):
            item = self.selection.item(i)
            item.setText('')
            item.setSizeHint(QSize(200, 56))
            existing = self.selection.itemWidget(item)
            if existing:
                self.selection.removeItemWidget(item)
                existing.hide()
                existing.deleteLater()
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(6, 4, 6, 4)
            layout.setSpacing(8)
            grip = label('')
            grip.setPixmap(icon('grip-vertical', color='#636366', size=18).pixmap(18, 18))
            layout.addWidget(grip)
            layout.addWidget(label(str(i + 1)))
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addWidget(label(f'P{pid}'))
            p = self.bundle.graph.platforms[pid]
            col.addWidget(label(f'平台宽度：{p.x_max - p.x_min:g} px', 'muted'))
            layout.addLayout(col, 1)
            delete = button('', lambda _, p_id=pid: self.remove_platform(p_id), 'x')
            delete.setObjectName('textButton')
            delete.setFixedWidth(25)
            delete.setAccessibleName(f'移除平台 P{pid}')
            layout.addWidget(delete)
            grip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.selection.setItemWidget(item, row)
        single = self.single_like()
        self.anchor_panel.setVisible(single)
        self._sync_multi_flower_ui()
        self.selection.setFixedHeight(76 if single else 128 if len(ids) == 2 else 168)
        merged = [s['platform_id'] for s in ((self.plan.anchor or {}).get('merged_steps') or ())] if self.plan and single else []
        names = ' → '.join(f'P{i}' for i in [*ids, *ids[:1]]) if not single else ' + '.join(f'P{i}' for i in [*ids, *merged])
        self.direction.setText(('单平台 · ' if single and ids else '') + (names or '—'))
        valid = self.plan and self.plan.closed and not self.plan.error
        self.route_state.setText('可达 · 闭环' if valid else '未通过' if self.plan else '待生成')
        state_color = '#30D158' if valid else '#FF453A' if self.plan else '#98989D'
        self.route_state.setStyleSheet('color:' + state_color)
        self.state_dot.setPixmap(icon('circle-filled', color=state_color, size=16).pixmap(16, 16))
        from src.ui.single_settings import describe
        extra = describe(self.plan.anchor) if self.plan and single else ''
        ends = (self.plan.anchor or {}).get('endpoints') if self.plan and single else None
        self.duration_key.setText('追怪范围' if single else '预计时间')
        self.duration_note.setVisible(not single)
        for fold in (self.actions_fold, self.guard_fold):
            if single:
                fold.setChecked(False)
            fold.setVisible(not single)
        if ends:
            self.duration.setText(f'{ends[0]:g} ↔ {ends[-1]:g}' + (f' · {extra}' if extra else ''))
        else:
            self.duration.setText((f'{self.plan.seconds:.1f} 秒 / 圈' + (f' · {extra}' if extra else '')) if self.plan else '—')
        self.guard_note.setText(self.result.text())
        self.map_value.setText(str(self.bundle.graph.map_id) if self.bundle else '')
        self.demo_button.setEnabled(self.demo.timeline is not None)
