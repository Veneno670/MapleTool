"""有界事件展示及只读预览输出入口。"""
from collections import deque
from datetime import datetime
import json
import threading
from PySide6.QtCore import Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox,
    QPlainTextEdit, QPushButton, QSpinBox)
from src.ui.theme import label


class EventBuffer:
    def __init__(self, capacity=2000):
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("队列容量须为正整数")
        self._events = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self.dropped_count = 0

    def append(self, event):
        with self._lock:
            if len(self._events) == self._events.maxlen:
                self.dropped_count += 1
            self._events.append(event)

    def drain(self, limit):
        with self._lock:
            return [self._events.popleft() for _ in range(min(max(0, limit), len(self._events)))]


# 人物识别原因（SelfObservation.reason）的中文说明；未列出的显示英文原样，便于排查
SELF_REASONS = {
    'templates_missing': '缺少角色模板', 'paused': '会话暂停中', 'no_strong_evidence': '未看到完整名字',
    'acquiring': '正在确认身份', 'acquire_multiple_strong': '画面里有多个相同名字',
    'acquire_in_other_region': '名字落在其他玩家位置', 'tracked_strong': '看到完整名字',
    'tracked_weak': '只看到部分特征', 'occluded_estimated': '被遮挡，按小地图与镜头估计',
    'occluded_unusable': '被遮挡，位置依据不足', 'ambiguous_overlap': '与其他玩家重叠，暂时分不清',
    'ambiguous_clusters': '附近有两个相似人物，暂时分不清', 'identity_switched': '身份已切换',
    'lost_timeout': '太久没看到自己，已丢失', 'dot_untrusted': '小地图黄点不可信',
    'scene_unmeasured': '无法测量镜头移动', 'error_over_limit': '估计误差过大',
    'world_jump': '定位跳变', 'out_of_frame': '估计位置在画面外', 'estimate_expired': '遮挡估计超时',
    'visual_conflict': '画面与估计矛盾', 'pose_unavailable': '小地图定位不可用',
    'map_changed': '地图已切换', 'session_changed': '新会话', 'shape_changed': '窗口尺寸变化',
}


def self_reason_text(reason) -> str:
    reason = str(reason or '')
    if reason.startswith('challenger_rejected_'):
        return '已拒绝疑似冒认'
    return SELF_REASONS.get(reason, reason or '原因未知')


def player_state_text(state) -> str:
    """人物识别一栏：直接看见（强/弱）、遮挡估计 ±Npx、不可用（原因）。"""
    if not isinstance(state, dict):
        return "未识别"
    position = state.get("position")
    if position == "visual":
        return "直接看见（强）" if state.get("evidence") == "strong" else "直接看见（弱）"
    if position == "estimated":
        error = state.get("error_screen") or (0., 0.)
        return f"遮挡估计 ±{max(float(error[0]), float(error[1])):.0f}px"
    return "不可用（" + self_reason_text(state.get("reason")) + "）"


# 总览状态栏：短文字 + 色调（ok / warn / idle），完整原因放在悬停提示里
SELF_STATUS_TEXTS = ('人物：—', '人物：直接看见', '人物：看见（弱）', '人物：估计 ±00px', '人物：未识别',
                     '人物：确认中', '人物：已丢失', '人物：缺少模板', '人物：已暂停', '人物：位置不可用')


def self_status(state, stale=False):
    """返回 (状态栏文字, 色调, 悬停提示)。"""
    if stale or not isinstance(state, dict):
        return '人物：—', 'idle', '人物识别：暂无新鲜数据'
    identity, position = state.get('identity'), state.get('position')
    reason = self_reason_text(state.get('reason'))
    ambiguous = '；身份暂时分不清，不会换人' if identity == 'ambiguous' else ''
    if position == 'visual':
        strong = state.get('evidence') == 'strong'
        return ('人物：直接看见' if strong else '人物：看见（弱）', 'ok' if strong else 'warn',
                f'人物识别：直接看见自己（{"完整名字" if strong else "部分特征"}）{ambiguous}')
    if position == 'estimated':
        error = state.get('error_screen') or (0., 0.)
        px = max(float(error[0]), float(error[1]))
        return (f'人物：估计 ±{px:.0f}px', 'warn',
                f'人物识别：{reason}，误差 ±{px:.0f}px{ambiguous}')
    text = {'unknown': '人物：未识别', 'acquiring': '人物：确认中', 'lost': '人物：已丢失'}.get(identity)
    if state.get('reason') == 'templates_missing':
        text = '人物：缺少模板'
    elif state.get('reason') == 'paused':
        text = '人物：已暂停'
    elif text is None:
        text = '人物：位置不可用'
    return text, 'idle', f'人物识别：{reason}（攻击暂停，不会为此移动）'


def event_text(event):
    timestamp = datetime.fromtimestamp(event.timestamp).strftime("%H:%M:%S")
    payload = event.payload
    message = str(payload.get("message", payload.get("state", event.kind)))[:500]
    return f"{timestamp}  [{event.kind}]  {message}"


def save_event_log(paths, events):
    directory = paths.logs_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = paths.checked(directory / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json"))
    data = {"producer": "mapletool-m7", "version": 1, "demo": True,
            "events": [{"timestamp": e.timestamp, "kind": e.kind, "payload": e.payload} for e in events]}
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    return path


class DiagnosticsPanel(QWidget):
    shot_requested = Signal()
    record_requested = Signal(int)
    record_stop_requested = Signal()
    m6_requested = Signal(str)
    export_requested = Signal()
    case_requested = Signal()

    def __init__(self, paths):
        super().__init__()
        self.paths = paths
        self.history = deque(maxlen=2000)
        self.dropped_count = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label("运行诊断", "title"))
        layout.addWidget(label("模拟事件与预览证据 · 未连接生产日志或 M6 服务", "muted"))
        self.stats = label("估算击杀：暂无", "muted")
        layout.addWidget(self.stats)
        self.m6_status = label("M6 状态未接入 · 重连状态未接入", "muted")
        layout.addWidget(self.m6_status)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        shot, record, stop = QPushButton("保存模拟截图"), QPushButton("开始只读录制"), QPushButton("停止录制")
        self.duration = QSpinBox()
        self.duration.setRange(1, 30)
        self.duration.setValue(10)
        self.duration.setSuffix(" 秒")
        self.record_btn, self.record_stop_btn = record, stop
        for widget in (shot, self.duration, record, stop):
            actions.addWidget(widget)
        actions.addStretch()
        layout.addLayout(actions)
        self.record_info = label("录制：尚未开始 · 最多30秒 / 5Hz · 保存可用的新帧", "muted")
        layout.addWidget(self.record_info)
        m6 = QHBoxLayout()
        m6.setSpacing(8)
        self.m6_box = QComboBox()
        for text, value in [("测谎倒计时", "countdown"), ("测谎进行中", "active"),
                            ("人工处理结束", "idle"), ("掉线", "disconnected")]:
            self.m6_box.addItem(text, value)
        emit = QPushButton("发送模拟 M6 事件")
        self.m6_emit = emit
        m6.addWidget(self.m6_box)
        m6.addWidget(emit)
        case = QPushButton("导出离线回放包")
        case.clicked.connect(self.case_requested.emit)
        m6.addWidget(case)
        m6.addStretch()
        layout.addLayout(m6)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.filter_box = QComboBox()
        for title, key in [("全部事件", ""), ("会话与操作", "session"), ("M6 模拟事件", "m6")]:
            self.filter_box.addItem(title, key)
        clear = QPushButton("清空显示")
        directory = QPushButton("打开 M7 输出目录")
        export = QPushButton("导出当前事件")
        filters.addWidget(self.filter_box)
        filters.addWidget(clear)
        filters.addWidget(export)
        filters.addStretch()
        filters.addWidget(directory)
        layout.addLayout(filters)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        layout.addWidget(self.log, 1)
        self.message = label("事件显示上限2000条 · 缺失的统计保留为暂无", "muted")
        layout.addWidget(self.message)
        shot.clicked.connect(self.shot_requested.emit)
        record.clicked.connect(lambda: self.record_requested.emit(self.duration.value()))
        stop.clicked.connect(self.record_stop_requested.emit)
        emit.clicked.connect(lambda: self.m6_requested.emit(self.m6_box.currentData()))
        clear.clicked.connect(self.clear)
        export.clicked.connect(self.export_requested.emit)
        directory.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.root))))
        self.filter_box.currentIndexChanged.connect(self._render)

    def clear(self):
        self.history.clear()
        self.log.clear()

    def set_snapshot(self, snapshot):
        def number(value):
            return "暂无" if value is None else str(value)
        c, p = snapshot.combat, snapshot.perception
        stats = c.get("stats") or {}
        self.stats.setText("  ·  ".join([
            "施法次数：" + number(stats.get("casts")),
            "估算击杀：" + number(stats.get("total_kills")),
            "决策峰值(ms)：" + number(c.get("max_tick_ms")),
            "人物识别：" + player_state_text(p.get("self")),
            "感知耗时(ms)：" + number(p.get("processing_ms")),
            "感知FPS：" + number(p.get("fps"))]))
        self.stats.setText(self.stats.text() + "\n" + "  ·  ".join([
            "捕获FPS（模拟）：" + number(snapshot.system.get("capture_fps")),
            "定位：" + ("有效" if (snapshot.system.get("pose") or {}).get("ok") and not p.get("stale") else "暂无有效定位"),
            "动作执行：" + ("忙碌" if c.get("action_running") is True else "空闲" if c.get("action_running") is False else "暂无"),
            "管理员标记（模拟）：" + number(snapshot.system.get("admin"))]))

    def accept_events(self, events):
        for event in events:
            if len(self.history) == self.history.maxlen:
                self.dropped_count += 1
            self.history.append(event)
            if event.kind in ("lie_detector", "disconnect"):
                state = event.payload.get("state")
                self.m6_status.setText("模拟 M6：" + str(state) +
                    (" · 已结束，等待人工重新开始模拟" if state == "idle" else " · 仅演示状态，真实服务未接入"))
        self._render()
        self.message.setText(f"显示 {len(self.history)} 条 · 已淘汰 {self.dropped_count} 条历史事件")

    def _render(self, *_):
        key = self.filter_box.currentData()
        selected = [e for e in self.history if not key
                    or (key == "m6" and e.kind in ("lie_detector", "disconnect"))
                    or (key == "session" and e.kind in ("session_start", "stop", "allow", "emergency"))]
        # 事件批次有界；文本总长度最多约1MiB，避免持续增长。
        self.log.setPlainText("\n".join(event_text(e) for e in selected))
        bar = self.log.verticalScrollBar()
        bar.setValue(bar.maximum())
