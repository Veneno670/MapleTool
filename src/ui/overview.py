"""依据用户选定的 Product Design 方案1实现会话概览。"""
from collections import deque
from datetime import datetime
from PySide6.QtCore import Signal, QSize, Qt, QEvent, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame, QPushButton,
    QScrollArea, QListWidget, QListWidgetItem, QLabel)
from src.ui.theme import label
from src.ui.icons import icon
from src.ui.config_store import MAPS


def divider(vertical=False):
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.VLine if vertical else QFrame.Shape.HLine)
    frame.setObjectName("divider")
    return frame


def icon_label(name, color="#91abbd", size=24):
    value = QLabel()
    value.setPixmap(icon(name, color, size).pixmap(size, size))
    value.setFixedSize(size, size)
    return value


class RecentList(QListWidget):
    resized = Signal()

    def viewportEvent(self, event):
        result = super().viewportEvent(event)
        if event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self.resized.emit)
        return result


class OverviewPanel(QWidget):
    settings_requested = Signal()

    def __init__(self):
        super().__init__()
        self.metrics = {}
        self.recent = deque(maxlen=12)
        body = QHBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(24)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 2, 4, 0)
        layout.setSpacing(16)
        self.session_label = label("会话待机", "hero")
        self.caption = label("选择策略并确认运行条件，准备开始模拟。", "muted")
        layout.addWidget(self.session_label)
        layout.addWidget(self.caption)
        self.resume_banner = label("恢复状态未接入", "badge")
        layout.addWidget(self.resume_banner)
        metrics = QHBoxLayout()
        metrics.setSpacing(18)
        for i, (key, title, asset) in enumerate([
            ("casts", "施法次数", "sparkles"), ("kills", "估算击杀", "swords"), ("tick", "决策耗时", "clock")]):
            if i:
                metrics.addWidget(divider(True))
            column = QVBoxLayout()
            heading = QHBoxLayout()
            heading.addWidget(icon_label(asset, size=20))
            heading.addWidget(label(title, "muted"))
            heading.addStretch()
            column.addLayout(heading)
            value = label("暂无", "metric")
            self.metrics[key] = value
            column.addWidget(value)
            metrics.addLayout(column, 1)
        layout.addLayout(metrics)
        layout.addSpacing(2)
        layout.addWidget(label("运行配置", "section"))
        fields = QHBoxLayout()
        self.map_button = QPushButton()
        self.skill_button = QPushButton()
        for button, name in [(self.map_button, "map"), (self.skill_button, "bolt")]:
            button.setObjectName("configTile")
            button.setIcon(icon(name, "#b1c5d5", 26))
            button.setIconSize(QSize(26, 26))
            button.setMinimumHeight(68)
            button.clicked.connect(self.settings_requested.emit)
            fields.addWidget(button, 1)
        layout.addLayout(fields)
        title = QHBoxLayout()
        title.addWidget(label("启动条件检查", "section"))
        title.addStretch()
        self.readiness = label("等待快照", "muted")
        title.addWidget(self.readiness)
        layout.addLayout(title)
        checks = QFrame()
        checks.setObjectName("checkGroup")
        check_layout = QVBoxLayout(checks)
        check_layout.setContentsMargins(0, 0, 0, 0)
        check_layout.setSpacing(0)
        self.check_rows = {}
        rows = [("window", "窗口", "模拟窗口是否已就绪"),
                ("foreground", "前台", "模拟焦点状态，不检查真实游戏"),
                ("navigation_ready", "导航", "模拟地图与路线数据是否可用"),
                ("allowed", "控制许可", "开启底部「允许模拟控制」后可启动")]
        for i, (key, name, subtitle) in enumerate(rows):
            if i:
                check_layout.addWidget(divider())
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(16, 10, 16, 10)
            status_icon = icon_label("circle", size=24)
            row_layout.addWidget(status_icon)
            words = QVBoxLayout()
            words.setSpacing(4)
            title_label = label(name + "：等待检查", "rowTitle")
            words.addWidget(title_label)
            words.addWidget(label(subtitle, "muted"))
            row_layout.addLayout(words, 1)
            state = label("暂无", "muted")
            row_layout.addWidget(state)
            check_layout.addWidget(row)
            self.check_rows[key] = (status_icon, title_label, state, name)
        layout.addWidget(checks)
        layout.addStretch()
        scroll.setWidget(content)
        body.addWidget(scroll, 7)
        right = QFrame()
        right.setObjectName("recentPanel")
        right.setMinimumWidth(260)
        right.setMaximumWidth(365)
        recent_layout = QVBoxLayout(right)
        recent_layout.setContentsMargins(18, 18, 18, 18)
        heading = QHBoxLayout()
        heading.addWidget(label("最近状态", "section"))
        heading.addStretch()
        clear = QPushButton("清空")
        clear.setObjectName("textButton")
        clear.clicked.connect(self.clear)
        heading.addWidget(clear)
        recent_layout.addLayout(heading)
        recent_layout.addWidget(divider())
        self.events = RecentList()
        self.events.setObjectName("recentEvents")
        self.events.setWordWrap(True)
        self.events.setSpacing(0)
        self.events.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Reserve scrollbar width: rebuilding rows must not toggle viewport width
        # and recursively schedule another layout of the same event history.
        self.events.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.events.resized.connect(self._render_events)
        recent_layout.addWidget(self.events, 1)
        self.system_info = label("等待状态更新", "muted")
        recent_layout.addWidget(self.system_info)
        self.detail_label = label("模拟状态待机 · 未连接游戏", "muted")
        recent_layout.addWidget(self.detail_label)
        body.addWidget(right, 4)

    def clear(self):
        self.recent.clear()
        self.events.clear()

    def accept_events(self, events):
        for event in events:
            self.recent.append(event)
        self._render_events()

    def _render_events(self):
        self.events.clear()
        width = max(150, self.events.viewport().width())
        for event in reversed(self.recent):
            item = QListWidgetItem()
            item_widget = QWidget(self.events.viewport())
            row = QHBoxLayout(item_widget)
            row.setContentsMargins(0, 12, 0, 12)
            row.setSpacing(10)
            time_label = label(datetime.fromtimestamp(event.timestamp).strftime("%H:%M:%S"), "muted")
            time_label.setFixedWidth(64)
            row.addWidget(time_label, 0)
            words = QVBoxLayout()
            message = str(event.payload.get("message", event.kind))
            for text, kind in [(message[:54] + ("…" if len(message) > 54 else ""), "rowTitle"),
                               ("模拟事件 · " + event.kind, "muted")]:
                text_label = label(text, kind)
                text_label.setFixedWidth(max(72, width - 74))
                words.addWidget(text_label)
            item_widget.setToolTip(message)
            row.addLayout(words, 1)
            # The row now owns the labels, so inherited theme fonts are available.
            for text_label in item_widget.findChildren(QLabel):
                if text_label is not time_label:
                    text_label.ensurePolished()
                    text_label.setFixedHeight(max(text_label.fontMetrics().height(),
                                                 text_label.heightForWidth(text_label.width())))
            item.setSizeHint(item_widget.sizeHint())
            self.events.addItem(item)
            self.events.setItemWidget(item, item_widget)

    def set_snapshot(self, snapshot, config):
        s, c = snapshot.system, snapshot.combat
        self.session_label.setText("会话运行中" if c.get("running") else "会话待机")
        self.caption.setText("正在执行模拟巡逻，可随时停止或急停。" if c.get("running")
                             else "选择策略并确认运行条件，准备开始模拟。")
        ac = s.get("anticheat") or {}
        if (ac.get("resume") or {}).get("pending"):
            self.session_label.setText("等待恢复战斗" if ac.get("state") == "IDLE" else "测谎中，战斗暂停")
            self.caption.setText("恢复由模拟后端按原策略执行，可在 M6 页面取消本次恢复。")
        stats = c.get("stats") or {}
        def number(value):
            return "暂无" if value is None else str(value)
        self.metrics["casts"].setText(number(stats.get("casts")))
        self.metrics["kills"].setText(number(stats.get("total_kills")))
        tick = c.get("last_tick_ms")
        self.metrics["tick"].setText("暂无" if tick is None else f"{tick:.1f} ms")
        self.map_button.setText("演示地图\n" + (s.get("map_title") or MAPS.get(s.get("map_id"), "暂无")))
        skill = config["combat"]["skill"]
        self.skill_button.setText("战斗技能\n" + (config["skills"][skill].get("title") or
            {"thunderbolt": "雷电术", "arrow": "方向技能"}.get(skill, skill)))
        for key, (status_icon, title, state, name) in self.check_rows.items():
            ready = bool(s.get(key))
            color = "#5cd5b7" if ready else "#d8aa71"
            status_icon.setPixmap(icon("check" if ready else "circle", color).pixmap(24,24))
            title.setText(name + ("：就绪" if ready else "：未就绪"))
            state.setText("已就绪" if ready else "待处理")
            state.setStyleSheet("color: " + color)
        ready = all(s.get(k) for k in self.check_rows)
        self.readiness.setText("全部就绪，可开始模拟" if ready else "检查下方未就绪条件")
        from src.ui.event_mapping import stop_reason
        self.detail_label.setText("正在停止… 等待动作线程退出" if c.get("action_running") else stop_reason(c.get("stop_reason")))
        admin = "管理员权限就绪" if s.get("admin") is True else "管理员权限未就绪"
        size = "客户区尺寸不符" if s.get("client_size_ok") is False else ""
        from src.player.backend import BACKENDS
        backend = BACKENDS.get(s.get('localization_backend', 'legacy'), '未知识别模块')
        self.system_info.setText(f"{admin} · {backend}\n{size}")
        self.system_info.setStyleSheet("color: #ff8d9c" if s.get("admin") is not True else "")
