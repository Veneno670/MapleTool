"""M6 状态视图；不在界面线程调度恢复。"""
import math
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QPushButton, QComboBox, QHBoxLayout
from src.ui.theme import label


def resume_text(snapshot):
    ac = snapshot.system.get("anticheat") or {}
    resume = ac.get("resume")
    if not isinstance(resume, dict) or "pending" not in resume:
        return "恢复状态未接入"
    if snapshot.perception.get("stale"):
        return "状态已过期 · 恢复倒计时未知"
    if resume.get("pending"):
        seconds = resume.get("in_s")
        if ac.get("state") != "IDLE":
            return "测谎中，战斗已暂停 · 结束后按原策略恢复"
        if seconds is None:
            return "待恢复 · 恢复倒计时未接入"
        if seconds <= 0:
            return "等待恢复条件"
        return f"测谎结束，{math.ceil(seconds)} 秒后恢复战斗"
    return snapshot.system.get("m7_resume_message") or ("战斗运行中" if snapshot.combat.get("running") else "当前无待恢复战斗")


class AnticheatPanel(QWidget):
    cancel_resume_requested = Signal()
    simulate_requested = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.addWidget(label("测谎与自动恢复", "title"))
        layout.addWidget(label("离线模拟 / 历史状态 · 未连接 M6 服务", "muted"))
        self.status = label("恢复状态未接入", "module")
        layout.addWidget(self.status)
        self.details = label("M6 状态未接入", "muted")
        layout.addWidget(self.details)
        self.cancel_btn = QPushButton("本次不要自动恢复")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_resume_requested)
        layout.addWidget(self.cancel_btn)
        layout.addWidget(label("只取消本轮待恢复；不会关闭长期自动恢复设置。F7 仅中断本轮鼠标跟随，不取消自动恢复，也不是全局急停。", "muted"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.scenario = QComboBox()
        for title, key in [("预告 COUNTDOWN", "countdown"), ("进行中 ACTIVE", "active"), ("冷却 COOLDOWN", "cooldown"), ("结束 IDLE", "idle")]:
            self.scenario.addItem(title, key)
        self.emit_btn = QPushButton("发送模拟状态")
        self.emit_btn.clicked.connect(lambda: self.simulate_requested.emit(self.scenario.currentData()))
        row.addWidget(self.scenario); row.addWidget(self.emit_btn)
        layout.addLayout(row)
        self.error = label("", "muted")
        layout.addWidget(self.error)
        layout.addStretch()
        layout.addWidget(label("断线重连 · 未接入", "section"))
        layout.addWidget(label("暂无连接状态与重连接口。运行时 auto_solve / auto_resume 开关尚未接入，配置修改需重启。", "muted"))

    def set_snapshot(self, snapshot, capabilities):
        ac = snapshot.system.get("anticheat") or {}
        resume = ac.get("resume") or {}
        mouse = ac.get("mouse") or {}
        self.status.setText(resume_text(snapshot))
        self.details.setText(f"状态：{ac.get('state', '未接入')}  ·  轮数：{ac.get('sessions', '暂无')}  ·  恢复策略：{resume.get('strategy') or '默认/暂无'}\n鼠标跟随：{mouse.get('active', '暂无')}  ·  已中断：{mouse.get('interrupted', '暂无')}  ·  移动次数：{mouse.get('moves', '暂无')}")
        capability = capabilities.get("cancel_auto_resume", "unavailable")
        self.cancel_btn.setEnabled(capability in ("simulated", "available") and resume.get("pending") is True and not snapshot.perception.get("stale"))
        self.cancel_btn.setToolTip("只读历史回放" if capability == "read_only" else "取消本轮恢复" if capability in ("simulated", "available") else "取消接口未接入")
        self.emit_btn.setEnabled(capability == "simulated")
        self.scenario.setEnabled(capability == "simulated")
        self.error.setText((ac.get("error") or "") + f"\n预告框：{ac.get('dialog_bbox')} · 区域：{ac.get('arena_roi')} · 目标：{ac.get('target')}\n缺少同帧绑定时仅显示坐标，不叠加到最新画面。")
