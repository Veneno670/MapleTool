"""演示配置编辑；启动时配置和磁盘待生效值分开展示。"""
import copy
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QFormLayout, QComboBox,
    QSpinBox, QLineEdit, QPushButton, QHBoxLayout, QPlainTextEdit, QScrollArea)
from src.ui.config_store import MAPS, SKILLS, LOGICAL_KEYS, defaults
from src.ui.theme import label


class SettingsPanel(QWidget):
    def __init__(self, store, startup):
        super().__init__()
        self.store, self.startup = store, copy.deepcopy(startup)
        self.snapshot = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label("配置工作区", "title"))
        layout.addWidget(label("仅保存 M7 演示配置 · 正式地图、技能标定与 M6 参数保持只读", "muted"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        form.setVerticalSpacing(12)
        self.map_box, self.skill_box, self.mode = QComboBox(), QComboBox(), QComboBox()
        for key, title in store.map_titles.items():
            self.map_box.addItem(title, key)
        for key, title in store.skill_titles.items():
            self.skill_box.addItem(title, key)
        self.mode.addItem("固定圈数", "laps")
        self.mode.addItem("自适应（模拟展示）", "adaptive")
        self.frequency = QSpinBox()
        self.frequency.setRange(0, 100)
        self.frequency.setSpecialValueText("关闭补环")
        form.addRow("演示地图", self.map_box)
        form.addRow("技能配置", self.skill_box)
        form.addRow("补环方式", self.mode)
        form.addRow("每 N 圈补环", self.frequency)
        self.key_edits = {}
        for key, title in zip(LOGICAL_KEYS, ("左", "右", "上", "下", "跳跃", "攻击")):
            edit = QLineEdit()
            edit.setMaximumWidth(220)
            self.key_edits[key] = edit
            form.addRow(title + " · 模拟映射", edit)
        self.readonly_groups = {}
        for title, key in [("技能详情","skills"),("战斗参数","combat"),("角色","physics"),("测谎","anticheat"),("巡逻路线","patrol_route"),("存储","runtime")]:
            value = startup.get(key)
            text = str(value) if value is not None else "暂无启动配置 · 未接入"
            widget = label(text,"muted")
            widget.setMaximumWidth(580)
            self.readonly_groups[title] = widget
            form.addRow(title+"（只读）",widget)
        self.runtime_toggle = QPushButton("测谎运行时开关 · 未接入")
        self.runtime_toggle.setEnabled(False)
        form.addRow("auto_solve / auto_resume",self.runtime_toggle)
        hotkey = QPushButton("全局急停热键 · 未接入"); hotkey.setEnabled(False)
        form.addRow("急停热键",hotkey)
        form.addRow(label("地图需手动指定，保存后重启生效。F7 仅中断本轮测谎鼠标跟随。","muted"))
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.compare = QPlainTextEdit()
        self.compare.setReadOnly(True)
        self.compare.setMaximumHeight(105)
        layout.addWidget(self.compare)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.save_btn = QPushButton("保存演示配置")
        self.save_btn.setObjectName("primary")
        reload_btn = QPushButton("重新加载磁盘配置")
        buttons.addWidget(self.save_btn)
        buttons.addWidget(reload_btn)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.message = label("保存会规范化 YAML 排版，并备份原文；重启 M7 后生效。", "muted")
        layout.addWidget(self.message)
        self.save_btn.clicked.connect(self.save)
        reload_btn.clicked.connect(self.reload)
        self.reload()

    def reload(self):
        try:
            snapshot = self.store.load()
        except (OSError, ValueError) as exc:
            self.snapshot = None
            self.save_btn.setEnabled(False)
            self.message.setText("加载失败，原文件未覆盖：" + str(exc))
            return
        self.snapshot = snapshot
        self.save_btn.setEnabled(True)
        cfg = snapshot.values
        for box, value in [(self.map_box, cfg["bot"]["map_id"]), (self.skill_box, cfg["combat"]["skill"]),
                           (self.mode, cfg["sweep"]["tower_trigger"])]:
            box.setCurrentIndex(box.findData(value))
        self.frequency.setValue(cfg["sweep"]["tower_every_laps"])
        for key, edit in self.key_edits.items():
            edit.setText(cfg["input"]["keys"][key])
        self._compare()
        self.message.setText("已加载磁盘配置 · 编辑后保存，重启 M7 后生效（保留原文备份）。")

    def _compare(self):
        def brief(cfg):
            return (f"地图：{self.store.map_titles.get(cfg['bot']['map_id'], '暂无')}  ·  "
                    f"技能：{self.store.skill_titles.get(cfg['combat']['skill'], cfg['combat']['skill'])}  ·  "
                    f"补环：{'固定圈数' if cfg['sweep']['tower_trigger'] == 'laps' else '自适应'}，"
                    f"每 {cfg['sweep']['tower_every_laps']} 圈  ·  "
                    "按键：" + "/".join(cfg['input']['keys'][k] for k in LOGICAL_KEYS))
        self.compare.setPlainText("启动时：" + brief(self.startup) + "\n磁盘值：" + brief(self.snapshot.values))

    def save(self):
        if self.snapshot is None:
            return
        changes = {"bot": {"map_id": self.map_box.currentData()}, "combat": {"skill": self.skill_box.currentData()},
                   "sweep": {"tower_trigger": self.mode.currentData(), "tower_every_laps": self.frequency.value()},
                   "input": {"keys": {k: edit.text().strip().upper() for k, edit in self.key_edits.items()}}}
        try:
            self.snapshot = self.store.save(changes, self.snapshot.revision)
        except (OSError, ValueError) as exc:
            self.message.setText("保存失败：" + str(exc))
            return
        self._compare()
        self.message.setText("已保存，重启 M7 预览后生效 · 当前模拟会话配置未改变")
