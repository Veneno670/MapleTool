"""Editable UI draft; never writes production configuration or changes a running core."""
import copy
import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
import yaml
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QLineEdit,
    QSpinBox, QDoubleSpinBox, QCheckBox, QScrollArea, QMessageBox, QFileDialog)
from src.ui.workspace.widgets import surface, button
from src.ui.workspace.widgets import label, divider, Switch, DisclosureButton
from src.ui.icons import icon
from PySide6.QtCore import Signal, QTimer
from src.common.profiles import merge
from src.anticheat.audio import audio_outputs
from src.anticheat.media import play_alert


# 测谎设置在工具记录页单独编辑和保存；其余字段属于配置页。
KEYS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") | {
    "LEFT", "RIGHT", "UP", "DOWN", "ALT", "CTRL", "SHIFT", "SPACE",
    *("F" + str(i) for i in range(1, 13))}
LIE_KEYS = ('enabled', 'solve', 'resume', 'delay', 'record_video', 'alert_sound', 'sound_path', 'sound_device')
# 「快速移动」是法师系二转技能（2101002 / 2201002 / 2301001），一转魔法师和其他职业都没有
TELEPORT_JOBS = frozenset({'法师（火，毒）', '巫师（火，毒）', '魔导师（火，毒）',
                           '法师（冰，雷）', '巫师（冰，雷）', '魔导师（冰，雷）', '牧师', '祭司', '主教'})


def has_teleport(job):
    return str(job or '').strip() in TELEPORT_JOBS


def read_startup(root):
    cfg = {}
    for name in ('default.yaml', 'local.yaml'):
        path = Path(root) / 'config' / name
        if path.exists():
            try:
                data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
            except yaml.YAMLError as exc:
                raise ValueError(f'{name} YAML 格式错误') from exc
            if not isinstance(data, dict):
                raise ValueError(f'{name} 顶层必须是对象')
            cfg = merge(cfg, data)
    return cfg


class SecondsSpinBox(QDoubleSpinBox):
    def textFromValue(self, value):
        return f'{value:.2f}'.rstrip('0').rstrip('.')


class WorkspaceSettings(QWidget):
    capture_requested = Signal(str)
    extract_requested = Signal()

    def __init__(self, paths, startup, *, store=None):
        super().__init__()
        self.setStyleSheet('')
        self.path = paths.checked(paths.config_dir / 'workspace-draft.json')
        self.startup = copy.deepcopy(startup)
        self.store = store
        from src.ui.skill_catalog import SkillCatalog
        self.catalog = SkillCatalog(store.root) if store else None
        self.restart_pending = False
        self._sound_preview = None
        self._sound_timer = QTimer(self)
        self._sound_timer.setInterval(50)
        self._sound_timer.timeout.connect(self.poll_sound_preview)
        self.saved = None
        self.revision = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 0, 4, 0)
        outer.setSpacing(10)
        title_label = label('配置', 'title')
        title_label.setFixedHeight(28)
        outer.addWidget(title_label)
        subtitle_label = label('角色设置保存后重启生效 · 手机通知单独保存后立即生效 · 测谎设置在「工具记录 › 测谎识别模块」', 'muted')
        subtitle_label.setFixedHeight(20)
        outer.addWidget(subtitle_label)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        body = QHBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(14)
        self.fields = {}
        left, ll = surface()
        right, rl = surface()
        ll.setContentsMargins(20, 16, 20, 16)
        rl.setContentsMargins(20, 16, 20, 16)
        ll.setSpacing(6)
        rl.setSpacing(14)
        ll.addWidget(label('角色与技能', 'section'))
        ll.addWidget(label('设置游戏内角色与主要技能、按键及移动参数', 'muted'))
        ll.addSpacing(4)
        self.character = QComboBox()
        self.character.setEditable(True)
        self.character.addItem('林皇')
        if store:
            self.character.addItems([name for name in store.profiles.list() if name != '林皇'])
        self.job = QComboBox()
        self.job.addItem('法师（冰，雷）')
        self.skill = QComboBox()
        self.skill.addItem('雷电术', 'thunderbolt')
        if self.catalog:
            self.job.addItems([name for name in self.catalog.jobs() if name != '法师（冰，雷）'])
        for title, key, widget in [('角色 ID', 'character', self.character), ('职业', 'job', self.job), ('主攻技能', 'skill', self.skill)]:
            ll.addWidget(label(title))
            if key == 'character' and store:
                row = QHBoxLayout()
                row.addWidget(widget, 1)
                capture = button('截取角色模板', lambda: self.capture_requested.emit(self.character.currentText().strip()), 'photo')
                row.addWidget(capture)
                ll.addLayout(row)
            else:
                ll.addWidget(widget)
            ll.addSpacing(4)
            self.fields[key] = widget
        self.skill_note = label('技能范围使用当前启动配置', 'muted')
        ll.addWidget(self.skill_note)
        self.attack = QLineEdit()
        self.jump = QLineEdit()
        self.speed = QSpinBox()
        self.speed.setRange(1, 300)
        self.speed.setSuffix('  %')
        self.power = QSpinBox()
        self.power.setRange(1, 300)
        self.power.setSuffix('  %')
        # 快速移动（瞬移）：按键 + 开关，和攻击、跳跃按键排在同一行；随角色保存
        self.teleport = QLineEdit()
        self.teleport.setPlaceholderText('未设置')
        self.teleport_enabled = Switch('使用快速移动')
        for items in [(('攻击按键', 'attack', self.attack), ('跳跃按键', 'jump', self.jump)),
                      (('移动速度', 'speed', self.speed), ('跳跃力', 'power', self.power))]:
            row = QHBoxLayout()
            row.setSpacing(14)
            for title, key, widget in items:
                col = QVBoxLayout()
                col.setSpacing(4)
                col.addWidget(label(title))
                col.addWidget(widget)
                row.addLayout(col, 1)
                self.fields[key] = widget
                if key in ('speed', 'power'):
                    col.addWidget(label('相对于游戏默认' + ('移动速度' if key == 'speed' else '跳跃力') + '的百分比', 'muted'))
            if items[0][1] == 'attack':
                col = QVBoxLayout()
                col.setSpacing(4)
                head = QHBoxLayout()
                head.setContentsMargins(0, 0, 0, 0)
                head.addWidget(label('快速移动'))
                head.addStretch()
                head.addWidget(self.teleport_enabled)
                col.addLayout(head)
                col.addWidget(self.teleport)
                row.addLayout(col, 1)
                self.fields['teleport'] = self.teleport
                self.fields['teleport_enabled'] = self.teleport_enabled
            ll.addLayout(row)
            if items[0][1] == 'attack':
                ll.addSpacing(8)
        ll.addStretch()

        # 双机硬件链路状态摘要（只读展示，不再写入 sendinput / focus_auto_return）
        hw_row = QHBoxLayout()
        hw_col = QVBoxLayout()
        hw_col.setSpacing(4)
        hw_col.addWidget(label('双机硬件链路', 'section'))
        esp_port = str((startup.get('input', {}).get('esp32') or {}).get('port') or '自动探测 COM')
        card_dev = (startup.get('capture', {}).get('card') or {}).get('device', 0)
        hw_col.addWidget(label(
            f'纯双机隔离模式 · 键鼠固件 ESP32-S3（{esp_port}） · HDMI 采集卡（{card_dev}）\n'
            '连接异常时自动急停并拒绝软件输入回退，保障游戏机纯净度', 'muted'))
        hw_badge = label('纯双机固定', 'badge')
        hw_badge.setWordWrap(False)
        hw_row.addLayout(hw_col, 1)
        hw_row.addWidget(hw_badge)
        rl.addLayout(hw_row)
        rl.addWidget(divider())

        self.motion_video = Switch('异常移动自动录像')
        row = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(label('异常移动自动录像', 'section'))
        col.addWidget(label('连续被推、按键不动或丢人物 ≥5 秒时，录下事发前后的游戏画面\n保存在 .runtime/recordings/motion', 'muted'))
        row.addLayout(col, 1)
        row.addWidget(self.motion_video)
        rl.addLayout(row)
        rl.addWidget(divider())
        self.fields['motion_video'] = self.motion_video

        from src.ui.bark_settings import BarkSettings
        self.bark = BarkSettings((store.root / 'config/bark.local.json') if store else
                                 paths.config_dir / 'bark.local.json', preview=store is None)
        rl.addWidget(self.bark)
        rl.addStretch()
        self.lie_panel = self.make_lie_panel()
        body.addWidget(left, 1)
        body.addWidget(right, 1)
        scroll.setWidget(content)
        scroll.setMinimumHeight(200)
        scroll.setMaximumHeight(510)
        outer.addWidget(scroll, 1)
        self.advanced_btn = DisclosureButton('高级设置　 窗口、捕获及其他参数（折叠）', asset='settings')
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setFixedHeight(44)
        outer.addWidget(self.advanced_btn)
        self.advanced = QWidget()
        advanced_layout = QHBoxLayout(self.advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        card_sz = (startup.get('capture', {}).get('card') or {}).get('size') or [1920, 1080]
        cw = card_sz[0] if isinstance(card_sz, (list, tuple)) and len(card_sz) >= 2 else 1920
        ch = card_sz[1] if isinstance(card_sz, (list, tuple)) and len(card_sz) >= 2 else 1080
        advanced_layout.addWidget(label(
            f"采集分辨率：{cw}×{ch}　｜　"
            f"默认地图：{startup.get('bot', {}).get('map_id', '—')}\n"
            "捕获、物理标定及战斗拟人化算法参数保持正式配置原值。", 'muted'), 1)
        self.extract_btn = button('从本地提取职业技能…', lambda: self.extract_requested.emit(), 'download')
        self.extract_btn.setVisible(store is not None)
        advanced_layout.addWidget(self.extract_btn)
        self.advanced.hide()
        self.advanced_btn.toggled.connect(self.advanced.setVisible)
        outer.addWidget(self.advanced)
        outer.addStretch()
        outer.addWidget(divider())
        row = QHBoxLayout()
        self.message = label('', 'muted')
        row.addWidget(self.message, 1)
        self.discard_btn = button('放弃修改', lambda: self.discard('config'))
        self.discard_btn.setMinimumWidth(120)
        self.save_btn = button('保存配置', lambda: self.save('config'), 'device-floppy', True)
        self.save_btn.setMinimumWidth(130)
        row.addWidget(self.discard_btn)
        row.addWidget(self.save_btn)
        outer.addLayout(row)
        for widget in self.fields.values():
            signal = (widget.toggled if isinstance(widget, QCheckBox)
                      else widget.textChanged if isinstance(widget, QLineEdit)
                      else widget.currentTextChanged if isinstance(widget, QComboBox)
                      else widget.valueChanged)
            signal.connect(self.changed)
        self.load()
        if store:
            self.job.currentTextChanged.connect(self.populate_skills)
            self.skill.currentIndexChanged.connect(self.update_skill_note)
            self.character.activated.connect(lambda *_: self.select_character())
            self.character.lineEdit().editingFinished.connect(self.select_character)
            self.populate_skills()
            self.discard()

    def make_lie_panel(self):
        """测谎设置面板：由本页统一读写保存，但显示在「工具记录 › 测谎识别模块」。"""
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        columns = QHBoxLayout()
        columns.setSpacing(14)
        left, ll = surface()
        right, rl = surface()
        for layout in (ll, rl):
            layout.setContentsMargins(20, 16, 20, 16)
            layout.setSpacing(12)
        self.enabled = Switch('启用测谎')
        self.solve = Switch('自动处理')
        self.resume = Switch('结束后恢复巡逻')
        row = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(label('测谎处理', 'section'))
        self.lie_scope = label('', 'muted')
        col.addWidget(self.lie_scope)
        row.addLayout(col, 1)
        enabled_label = label('启用测谎')
        enabled_label.setStyleSheet('font-size:13px;')
        enabled_label.setWordWrap(False)
        row.addWidget(enabled_label)
        row.addWidget(self.enabled)
        ll.addLayout(row)
        ll.addWidget(divider())
        self.fields['enabled'] = self.enabled
        for key, widget, title, hint in [
            ('solve', self.solve, '自动处理', '检测到测谎后通过 ESP32 硬件鼠标自动跟随并通过 ESC 关闭结果框'),
            ('resume', self.resume, '结束后恢复巡逻', '测谎确认完成后自动恢复巡逻；若弹窗未关掉则立即停巡逻并推送告警'),
        ]:
            row = QHBoxLayout()
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(label(title))
            col.addWidget(label(hint, 'muted'))
            row.addLayout(col, 1)
            row.addWidget(widget)
            ll.addLayout(row)
            ll.addWidget(divider())
            self.fields[key] = widget
        row = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(label('恢复等待时间'))
        col.addWidget(label('测谎处理完成后，等待指定时间再恢复巡逻', 'muted'))
        row.addLayout(col, 1)
        self.delay = SecondsSpinBox()
        self.delay.setDecimals(2)
        self.delay.setRange(0, 60)
        self.delay.setSuffix('  秒')
        self.delay.setFixedWidth(125)
        row.addWidget(self.delay)
        ll.addLayout(row)
        self.fields['delay'] = self.delay
        ll.addStretch()
        hint, hl = surface()
        hint.setStyleSheet('QFrame#surface {background:#162436; border:1px solid #244568; border-radius:10px;}')
        row = QHBoxLayout()
        glyph = label('')
        glyph.setPixmap(icon('info-circle', color='#0A84FF', size=24).pixmap(24, 24))
        glyph.setFixedWidth(30)
        row.addWidget(glyph)
        text_col = QVBoxLayout()
        title = label('本轮测谎处理可按 F7 中断')
        title.setStyleSheet('color:#64D2FF;font-weight:600;')
        text_col.addWidget(title)
        text_col.addWidget(label('仅中断当前正在执行的测谎处理，不影响其他功能。', 'muted'))
        row.addLayout(text_col, 1)
        hl.addLayout(row)
        ll.addWidget(hint)
        rl.addWidget(label('录像与提示音', 'section'))
        rl.addWidget(label('检测到测谎时留存录像并提醒（自动保留最近 30 条录像）', 'muted'))
        rl.addWidget(divider())
        self.record_video = Switch('自动录像')
        self.alert_sound = Switch('提示音')
        for key, widget, title, hint_text in [
            ('record_video', self.record_video, '检测到测谎自动录像', '录制游戏窗口，测谎结束后保存视频'),
            ('alert_sound', self.alert_sound, '检测到测谎播放提示音', '固定播放 10 秒；长音频只播放前 10 秒'),
        ]:
            row = QHBoxLayout()
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(label(title))
            col.addWidget(label(hint_text, 'muted'))
            row.addLayout(col, 1)
            row.addWidget(widget)
            rl.addLayout(row)
            self.fields[key] = widget
        self.sound_path = QLineEdit()
        self.sound_path.setReadOnly(True)
        self.sound_path.setPlaceholderText('未选择提示音（WAV / MP3 / WMA）')
        self.fields['sound_path'] = self.sound_path
        row = QHBoxLayout()
        row.addWidget(self.sound_path, 1)
        self.sound_choose = button('选择音频…', self.choose_sound, 'folder-open')
        row.addWidget(self.sound_choose)
        rl.addLayout(row)
        rl.addWidget(label('提示音输出设备'))
        row = QHBoxLayout()
        self.sound_device = QComboBox()
        self.fields['sound_device'] = self.sound_device
        row.addWidget(self.sound_device, 1)
        self.sound_refresh = button('刷新', self.refresh_sound_devices, 'refresh')
        row.addWidget(self.sound_refresh)
        self.refresh_sound_devices()
        rl.addLayout(row)
        row = QHBoxLayout()
        self.sound_test = button('测试播放', self.test_sound)
        self.sound_status = label('试听立即生效；自动提示音需保存后重启。', 'muted')
        row.addWidget(self.sound_test)
        row.addWidget(self.sound_status, 1)
        rl.addLayout(row)
        rl.addWidget(label('短音频循环至 10 秒。录像为 30 FPS，保存在 .runtime/recordings/lie-detector，可在「识别记录」中打开。', 'muted'))
        rl.addStretch()
        columns.addWidget(left, 1)
        columns.addWidget(right, 1)
        outer.addLayout(columns, 1)
        outer.addWidget(divider())
        row = QHBoxLayout()
        self.lie_message = label('', 'muted')
        row.addWidget(self.lie_message, 1)
        self.lie_discard_btn = button('放弃修改', lambda: self.discard('lie'))
        self.lie_discard_btn.setMinimumWidth(120)
        self.lie_save_btn = button('保存测谎设置', lambda: self.save('lie'), 'device-floppy', True)
        self.lie_save_btn.setMinimumWidth(150)
        row.addWidget(self.lie_discard_btn)
        row.addWidget(self.lie_save_btn)
        outer.addLayout(row)
        return panel

    def section_dirty(self, section):
        if self.saved is None:
            return False
        current = self.values()
        keys = LIE_KEYS if section == 'lie' else [k for k in current if k not in LIE_KEYS]
        changed = any(current[k] != self.saved[k] for k in keys)
        return changed or (section == 'config' and getattr(self, '_profile_selection_pending', False))

    def section_values(self, section):
        """Only the requested section comes from the widgets; the other keeps its saved value."""
        current = self.values()
        if section is None:
            return current
        own = lambda k: (k in LIE_KEYS) == (section == 'lie')
        return {k: (current[k] if own(k) else self.saved[k]) for k in current}

    def populate_skills(self, *_):
        selected = self.skill.currentData()
        self.skill.blockSignals(True)
        self.skill.clear()
        if self.job.currentText() == '法师（冰，雷）' and (not self.catalog or not self.catalog.skill('thunderbolt')):
            self.skill.addItem('雷电术（已标定）', 'thunderbolt')
        if self.catalog:
            for row in self.catalog.skills(self.job.currentText()):
                source = 'meowdb 射程' if row.get('range_source') == 'meowdb' else 'WZ 范围'
                self.skill.addItem(f"{row['name']}（{source}）", row['key'])
        self.skill.setCurrentIndex(max(0, self.skill.findData(selected)))
        self.skill.blockSignals(False)
        self.update_skill_note()

    def update_skill_note(self, *_):
        if not self.catalog:
            return
        row = self.catalog.skill(self.skill.currentData())
        if self.skill.currentData() == 'thunderbolt' and not row:
            self.skill_note.setText('雷电术 · 使用已实测标定范围')
        elif row and row.get('taper'):
            lt, rb, t = row['range']['lt'], row['range']['rb'], row['taper']
            self.skill_note.setText(
                f"梯形射程（{row.get('range_source')}）：身前 {-rb[0]:g}–{-lt[0]:g}px，"
                f"近端上 {-t['near_top']:g} / 下 {t['near_bottom']:g}，远端上 {-lt[1]:g} / 下 {rb[1]:g}"
                f" · 太近打不到 · 等级 {row['level']} · 保存并重启后使用")
        elif row:
            self.skill_note.setText(f"WZ 原始范围：{row['range']['lt']} → {row['range']['rb']} · 等级 {row['level']} · 保存并重启后使用")
        else:
            self.skill_note.setText('当前职业没有可用的范围技能，请先提取本地技能')

    def select_character(self):
        if not self.store:
            return
        from src.common.profiles import character_name
        try:
            name = character_name(self.character.currentText())
            if name == self.saved['character']:
                return
            current = self.values()
            if any(current[k] != self.saved[k] for k in current if k != 'character'):
                result = QMessageBox.question(
                    self, '切换角色', '当前角色有未保存修改，是否保存？',
                    QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
                if result == QMessageBox.StandardButton.Cancel:
                    self.character.setCurrentText(self.saved['character'])
                    return
                if result == QMessageBox.StandardButton.Save:
                    self.character.setCurrentText(self.saved['character'])
                    self.save()
                    if self.dirty:
                        return
            original = self.startup
            profile = self.store.observe_profile(name)
            self.startup = merge(original, profile)
            self.saved = self.defaults()
            self.saved['character'] = name
            self.startup = original
            self._profile_selection_pending = False
            self.discard()
            self._profile_selection_pending = True
            self.message.setText('已加载角色资料 · 保存后重启切换角色')
        except (OSError, ValueError) as exc:
            self.message.setText('加载角色失败：' + str(exc))

    def test_sound(self):
        if self._sound_preview is not None:
            self._sound_preview['stop'].set()
            self.sound_test.setEnabled(False)
            self.sound_status.setText('正在停止试听…')
            return
        path = self.sound_path.text()
        if not Path(path).is_file():
            self.sound_status.setText('请先选择存在的音频文件')
            return
        device = self.sound_device.currentData() or ''
        job = dict(stop=threading.Event(), done=threading.Event(), error='')
        player = play_alert

        def run():
            try:
                player(path, job['stop'], duration_s=10., output_device=device)
            except Exception as exc:
                job['error'] = str(exc)
            finally:
                job['done'].set()

        self._sound_preview = job
        self.sound_test.setText('停止播放')
        self.sound_status.setText('试听中（10 秒）：' + self.sound_device.currentText())
        self._sound_timer.start()
        threading.Thread(target=run, daemon=True, name='SoundPreview').start()

    def poll_sound_preview(self):
        job = self._sound_preview
        if job is None or not job['done'].is_set():
            return
        self._sound_timer.stop()
        self._sound_preview = None
        self.sound_test.setText('测试播放')
        self.sound_test.setEnabled(True)
        self.sound_status.setText('试听失败：' + job['error'] if job['error'] else
                                  '试听已停止' if job['stop'].is_set() else '试听结束')

    def stop_sound_preview(self):
        if self._sound_preview is not None:
            self._sound_preview['stop'].set()
        self._sound_timer.stop()

    def choose_sound(self):
        parent = self
        proxy = self.window().graphicsProxyWidget()
        if proxy is not None and proxy.scene() is not None:
            views = proxy.scene().views()
            if views:
                parent = views[0].window()
        path, _ = QFileDialog.getOpenFileName(parent, '选择测谎提示音', self.sound_path.text(),
                                              '音频文件 (*.wav *.mp3 *.wma)')
        if path:
            self.sound_path.setText(str(Path(path).resolve()))
            self.alert_sound.setChecked(True)

    def refresh_sound_devices(self):
        selected = self.sound_device.currentData()
        if selected is None:
            selected = self.startup.get('anticheat', {}).get('alert_sound_device', '')
        self.sound_device.blockSignals(True)
        self.sound_device.clear()
        self.sound_device.addItem('系统默认播放设备', '')
        try:
            for device_id, name in audio_outputs():
                self.sound_device.addItem(name, device_id)
        except Exception as exc:
            self.sound_device.setToolTip('读取音频设备失败：' + str(exc))
        index = self.sound_device.findData(selected)
        if index < 0:
            self.sound_device.addItem('已保存的设备（当前未连接）', selected)
            index = self.sound_device.count() - 1
        self.sound_device.setCurrentIndex(index)
        self.sound_device.blockSignals(False)

    def defaults(self):
        c = self.startup
        return dict(
            character=c.get('character', {}).get('name', '林皇'),
            job=c.get('character', {}).get('job', '法师（冰，雷）'),
            skill=c.get('combat', {}).get('skill', 'thunderbolt'),
            attack=c.get('input', {}).get('keys', {}).get('attack', 'A'),
            jump=c.get('input', {}).get('keys', {}).get('jump', 'ALT'),
            teleport=c.get('input', {}).get('keys', {}).get('teleport', '') or '',
            teleport_enabled=(bool(c.get('motion', {}).get('teleport', 0))
                              and bool(c.get('input', {}).get('keys', {}).get('teleport'))
                              and has_teleport(c.get('character', {}).get('job', '法师（冰，雷）'))),
            speed=c.get('physics', {}).get('speed_percent', 108),
            power=c.get('physics', {}).get('jump_percent', 100),
            motion_video=c.get('diagnostics', {}).get('motion_video', {}).get('enabled', True),
            enabled=c.get('anticheat', {}).get('enabled', True),
            solve=c.get('anticheat', {}).get('auto_solve', True),
            resume=c.get('anticheat', {}).get('auto_resume', True),
            delay=c.get('anticheat', {}).get('resume_delay_s', 2),
            record_video=c.get('anticheat', {}).get('record_video', True),
            alert_sound=c.get('anticheat', {}).get('alert_sound_enabled', False),
            sound_path=c.get('anticheat', {}).get('alert_sound_path', ''),
            sound_device=c.get('anticheat', {}).get('alert_sound_device', ''),
        )

    def values(self):
        return dict(
            character=self.character.currentText().strip(),
            job=self.job.currentText(),
            skill=self.skill.currentData(),
            attack=self.attack.text().strip().upper(),
            jump=self.jump.text().strip().upper(),
            speed=self.speed.value(),
            teleport=self.teleport.text().strip().upper(),
            teleport_enabled=self.teleport_enabled.isChecked() and has_teleport(self.job.currentText()),
            motion_video=self.motion_video.isChecked(),
            power=self.power.value(),
            enabled=self.enabled.isChecked(),
            solve=self.solve.isChecked(),
            resume=self.resume.isChecked(),
            delay=self.delay.value(),
            record_video=self.record_video.isChecked(),
            alert_sound=self.alert_sound.isChecked(),
            sound_path=self.sound_path.text(),
            sound_device=self.sound_device.currentData(),
        )

    @property
    def dirty(self):
        return self.saved is not None and (self.values() != self.saved or getattr(self, '_profile_selection_pending', False))

    def changed(self, *_):
        mage = has_teleport(self.job.currentText())
        self.teleport.setEnabled(mage)
        self.teleport_enabled.setEnabled(mage)
        if not mage and self.teleport_enabled.isChecked():
            self.teleport_enabled.blockSignals(True)
            self.teleport_enabled.setChecked(False)
            self.teleport_enabled.blockSignals(False)
        tip = ('快速移动按键与开关：平台内赶远路时自动瞬移并留末段自然收步；临近断崖不用' if mage else
               '快速移动只有法师系二转后才有（法师 / 巫师 / 魔导师、牧师 / 祭司 / 主教）')
        self.teleport.setToolTip(tip)
        self.teleport_enabled.setToolTip(tip)
        self.teleport.setPlaceholderText('未设置' if mage else '当前职业没有')
        self.solve.setEnabled(self.enabled.isChecked())
        self.resume.setEnabled(self.enabled.isChecked())
        self.delay.setEnabled(self.enabled.isChecked() and self.resume.isChecked())
        self.record_video.setEnabled(self.enabled.isChecked())
        self.alert_sound.setEnabled(self.enabled.isChecked())
        self.sound_choose.setEnabled(self.enabled.isChecked())
        self.sound_device.setEnabled(self.enabled.isChecked())
        self.sound_refresh.setEnabled(self.enabled.isChecked())
        idle = ('已保存，重启后生效' if self.restart_pending else '正式配置 · 仅启动时读取') if self.store else '界面草稿 · 正式保存接口待接入'
        self.message.setText('有未保存修改 · 当前运行配置不会改变' if self.section_dirty('config') else idle)
        self.lie_message.setText('有未保存修改 · 当前运行配置不会改变' if self.section_dirty('lie') else idle)
        if self.saved is not None:
            self.lie_scope.setText(f"随角色保存 · 当前角色：{self.saved['character']} · 保存后重启生效")

    def load(self):
        self.saved = self.defaults()
        self._committed_values = copy.deepcopy(self.saved)
        if self.store:
            self.discard()
            return
        try:
            raw = self.path.read_bytes() if self.path.exists() else b''
            self.revision = hashlib.sha256(raw).hexdigest()
            if raw:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError('草稿必须是对象')
                for obsolete in ('localization_backend', 'focus_auto_return', 'hardware_input'):
                    data.pop(obsolete, None)
                for key in ('record_video', 'alert_sound', 'sound_path', 'sound_device', 'motion_video',
                            'teleport', 'teleport_enabled'):
                    data.setdefault(key, self.defaults()[key])
                self.validate(data)
                self.saved.update(data)
            self.discard()
        except (OSError, ValueError, TypeError) as exc:
            self.discard()
            self.message.setText('草稿读取失败，原文件保留：' + str(exc))
            self.save_btn.setEnabled(False)

    def discard(self, section=None):
        if getattr(self, '_profile_selection_pending', False) and section != 'lie':
            section = None
        if section is None:
            if self.store and getattr(self, '_profile_selection_pending', False):
                self.saved = copy.deepcopy(self._committed_values)
            self._profile_selection_pending = False
        for key, widget in self.fields.items():
            if section is not None and (key in LIE_KEYS) != (section == 'lie'):
                continue
            value = self.saved[key]
            if isinstance(widget, QCheckBox):
                widget.setChecked(value)
            elif isinstance(widget, QLineEdit):
                widget.setText(value)
            elif isinstance(widget, QComboBox):
                if key in ('skill', 'sound_device'):
                    index = widget.findData(value)
                    if key == 'sound_device' and index < 0:
                        widget.addItem('已保存的设备（当前未连接）', value)
                        index = widget.count() - 1
                    widget.setCurrentIndex(index)
                else:
                    widget.setCurrentText(value)
            else:
                widget.setValue(value)
        self.changed()

    def validate(self, values):
        if set(values) != set(self.defaults()):
            raise ValueError('草稿字段不完整')
        if not isinstance(values['character'], str) or not 1 <= len(values['character'].strip()) <= 32:
            raise ValueError('角色名称须为1–32个字符')
        if not self.store:
            if values['job'] != '法师（冰，雷）' or values['skill'] != 'thunderbolt':
                raise ValueError('职业或技能未支持')
        elif not (values['job'] == '法师（冰，雷）' and values['skill'] == 'thunderbolt'):
            skill = self.catalog.skill(values['skill'])
            if not skill or skill['job'] != values['job'] or not skill.get('range'):
                raise ValueError('职业和技能不匹配或范围数据缺失')
        keys = self.startup.get('input', {}).get('keys', {})
        selected = [keys.get(k, k.upper()) for k in ('left', 'right', 'up', 'down')] + [values['attack'], values['jump']]
        if not isinstance(values['teleport'], str) or type(values['teleport_enabled']) is not bool:
            raise ValueError('快速移动设置无效')
        if values['teleport']:
            selected.append(values['teleport'])
        elif values['teleport_enabled']:
            raise ValueError('使用快速移动需要先设置快速移动按键')
        if values['teleport_enabled'] and not has_teleport(values['job']):
            raise ValueError('当前职业没有快速移动（只有法师系二转后才有）')
        if any(k not in KEYS for k in selected) or len(set(selected)) != len(selected):
            raise ValueError('按键无效或重复')
        for k in ('speed', 'power'):
            if type(values[k]) is not int or not 1 <= values[k] <= 300:
                raise ValueError('移动参数超出范围')
        for k in ('enabled', 'solve', 'resume', 'record_video', 'alert_sound', 'motion_video'):
            if type(values[k]) is not bool:
                raise ValueError('开关值无效')
        if not isinstance(values['sound_path'], str):
            raise ValueError('提示音路径须为文本')
        if not isinstance(values['sound_device'], str):
            raise ValueError('提示音播放通道无效')
        if values['alert_sound']:
            path = Path(values['sound_path'])
            if not path.is_absolute() or not path.is_file() or path.suffix.lower() not in ('.wav', '.mp3', '.wma'):
                raise ValueError('请选择存在的 WAV、MP3 或 WMA 提示音文件')
        if type(values['delay']) not in (float, int) or not 0 <= values['delay'] <= 60:
            raise ValueError('恢复等待超出范围')

    def save(self, section=None):
        tmp = None
        message = self.lie_message if section == 'lie' else self.message
        try:
            values = self.section_values(section)
            self.validate(values)
            if self.store:
                self.store.save(values, self.saved)
                self.saved = values
                self._committed_values = copy.deepcopy(values)
                self._profile_selection_pending = False
                self.restart_pending = True
                self.changed()
                return
            raw = self.path.read_bytes() if self.path.exists() else b''
            if hashlib.sha256(raw).hexdigest() != self.revision:
                raise ValueError('草稿已被外部修改，请重新打开页面')
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(values, ensure_ascii=False, indent=2).encode('utf-8')
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(payload)
            os.replace(tmp, self.path)
            self.revision = hashlib.sha256(payload).hexdigest()
            self.saved = values
            self.changed()
            message.setText('草稿已保存 · 下次打开回填，未写入正式配置')
        except (OSError, ValueError) as exc:
            message.setText('保存失败：' + str(exc))
        finally:
            if tmp and tmp.exists():
                tmp.unlink()
