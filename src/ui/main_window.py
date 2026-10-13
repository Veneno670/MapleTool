"""MapleTool 控制台主窗口：实时画面、状态、允许控制开关、急停、Claude 指令日志。"""

from __future__ import annotations

import json

import cv2
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from src.core import ConsoleCore

OK, BAD, WARN = "#2e9d57", "#d64545", "#c98a1b"


class EventRelay(QObject):
    """桥接线程 → UI 线程。"""
    event = Signal(dict)


def _fmt_event(e: dict) -> str:
    kind = e.get("type")
    if kind == "cmd":
        body = e.get("body")
        detail = json.dumps(body, ensure_ascii=False) if body else e.get("path", "")
        return f"[{e['ts']}] Claude → {e['cmd']} {detail}"
    if kind == "result":
        r = e["result"]
        r = r.get("result", r)  # experiment 结果嵌套一层
        status = "完成" if r and r.get("ok") else f"中断: {r.get('error') if r else '?'}"
        return f"[{e['ts']}] ← {e['cmd']} {status}"
    if kind == "stop":
        return f"[{e['ts']}] ■ 急停：{e['reason']}"
    if kind == "allow":
        return f"[{e['ts']}] 允许控制 = {'开' if e['value'] else '关'}"
    if kind == "lie_detector":
        return f"[{e['ts']}] ◆ 测谎 {e['from']} → {e['state']}  {e.get('message', '')}"
    if kind == "lie_detector_resume":
        if e.get("transient"):
            return f"[{e['ts']}] ◆ 测谎瞬时误触发，原巡逻继续"
        ok = f"已恢复战斗 strategy={e.get('strategy')}" if e.get("ok") else f"恢复失败：{e.get('error')}"
        return f"[{e['ts']}] ◆ 测谎结束，{ok}"
    return f"[{e['ts']}] {e}"


class MainWindow(QMainWindow):
    def __init__(self, core: ConsoleCore, bridge_url: str):
        super().__init__()
        self.core = core
        self.setWindowTitle("MapleTool 控制台")
        self.resize(1280, 760)

        self.preview = QLabel("等待游戏画面…")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(683, 384)
        self.preview.setStyleSheet("background:#111;color:#888;")

        self.status_labels: dict[str, QLabel] = {}
        status_box = QGroupBox("状态")
        grid = QGridLayout(status_box)
        rows = [("admin", "管理员权限"), ("window", "游戏窗口"), ("client", "Client Area"),
                ("dpi", "DPI"), ("foreground", "游戏前台"), ("capture", "捕获"),
                ("keys", "按下的键"), ("facing", "朝向"), ("pose", "世界坐标"),
                ("platform", "平台 / 绳"), ("minimap", "小地图对齐"), ("anticheat", "测谎"),
                ("storage", "运行文件")]
        for i, (key, title) in enumerate(rows):
            grid.addWidget(QLabel(title), i, 0)
            label = QLabel("-")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(label, i, 1)
            self.status_labels[key] = label

        self.allow_box = QCheckBox("允许 Claude 控制角色")
        self.allow_box.toggled.connect(self.core.set_allowed)
        self.stop_btn = QPushButton("急停（松开全部按键）")
        self.stop_btn.setMinimumHeight(48)
        self.stop_btn.setStyleSheet(f"background:{BAD};color:white;font-weight:bold;")
        self.stop_btn.clicked.connect(self._on_stop)
        shot_btn = QPushButton("截图")
        shot_btn.clicked.connect(self._on_shot)

        bridge_label = QLabel(f"桥接：{bridge_url}")
        bridge_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)

        side = QVBoxLayout()
        side.addWidget(status_box)
        side.addWidget(self.allow_box)
        side.addWidget(self.stop_btn)
        side.addWidget(shot_btn)
        side.addWidget(bridge_label)
        side.addWidget(QLabel("指令日志"))
        side.addWidget(self.log_view, 1)

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.addWidget(self.preview, 2)
        side_widget = QWidget()
        side_widget.setLayout(side)
        side_widget.setMinimumWidth(420)
        layout.addWidget(side_widget, 1)
        self.setCentralWidget(root)

        self.relay = EventRelay()
        self.relay.event.connect(self._on_event)
        core.add_sink(self.relay.event.emit)

        self.frame_timer = QTimer(self, interval=100, timeout=self._refresh_frame)
        self.status_timer = QTimer(self, interval=500, timeout=self._refresh_status)
        self.frame_timer.start()
        self.status_timer.start()
        self._refresh_status()

    def _set(self, key: str, text: str, color: str | None = None) -> None:
        label = self.status_labels[key]
        label.setText(text)
        label.setStyleSheet(f"color:{color};" if color else "")

    def _refresh_status(self) -> None:
        s = self.core.status()
        self._set("admin", "是" if s["admin"] else "否（游戏收不到按键，请以管理员启动）",
                  OK if s["admin"] else BAD)
        w = s["window"]
        if w is None:
            for key in ("window", "client", "dpi", "foreground"):
                self._set(key, "-")
            self._set("window", "未找到「%s」" % self.core.windows.title, BAD)
        else:
            self._set("window", f"{w['title']}  hwnd={w['hwnd']}  {w['class']}", OK)
            cw, ch = w["client"][2], w["client"][3]
            self._set("client", f"{cw}×{ch} @ ({w['client'][0]}, {w['client'][1]})",
                      OK if w["client_size_ok"] else BAD)
            scale = w["dpi"] / 96 * 100
            self._set("dpi", f"{w['dpi']}（{scale:.0f}%）", OK if w["dpi"] == 96 else WARN)
            self._set("foreground", "是" if w["foreground"] else "否", OK if w["foreground"] else WARN)
        c = s["capture"]
        err = f"  {c['last_error']}" if c["last_error"] and c["backend"] == "none" else ""
        self._set("capture", f"{c['backend']}  {c['fps']} FPS{err}")
        self._set("keys", ", ".join(s["input"]["active"]) or "无")
        self._set("facing", s["input"]["facing"])
        self._set("storage", f"{s['storage_mb']} MB")
        p = s["pose"]
        if p.get("ok"):
            self._set("pose", f"x={p['x']}  脚底y={p['feet_y']}  (原始 {p['raw'][0]}, {p['raw'][1]})", OK)
            where = f"P{p['platform']}" if p["platform"] else (f"绳 R{p['rope']}" if p["rope"] else "空中")
            self._set("platform", where, OK if p["platform"] or p["rope"] else WARN)
            m = p["minimap"]
            self._set("minimap", f"分数 {m['score']}  偏移 {m['offset']}{'（沿用）' if m['held'] else ''}"
                      f"  视觉 {s['vision_fps']} FPS")
        else:
            self._set("pose", p.get("reason", "-"), BAD)
            self._set("platform", "-")
            self._set("minimap", f"视觉 {s['vision_fps']} FPS")
        a = s["anticheat"]
        mouse = a["mouse"]
        text = f"{a['state']}  已遇到 {a['sessions']} 次"
        if mouse["active"]:
            text += f"  鼠标{'已中断' if mouse['interrupted'] else '跟随中'} {mouse['moves']} 次（{mouse['interrupt_key']} 中断）"
        if a["error"] or mouse["error"]:
            text += f"  错误：{a['error'] or mouse['error']}"
        self._set("anticheat", text, BAD if a["error"] else (WARN if a["active"] else OK))
        if self.allow_box.isChecked() != s["allowed"]:
            self.allow_box.blockSignals(True)
            self.allow_box.setChecked(s["allowed"])
            self.allow_box.blockSignals(False)

    def _refresh_frame(self) -> None:
        pkt = self.core.capture.get_frame()
        if pkt is None:
            return
        img = pkt.image
        latest = self.core.localizer.latest if self.core.localizer else None
        if latest and latest.minimap and latest.minimap.inner_box:
            img = img.copy()
            x, y, w, h = latest.minimap.inner_box
            cv2.rectangle(img, (x - 1, y - 1), (x + w, y + h), (0, 200, 255), 1)
            if latest.minimap.dot_local:
                dx, dy = latest.minimap.dot_local
                cv2.circle(img, (int(x + dx), int(y + dy)), 6, (0, 0, 255), 1)
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        self.preview.setPixmap(QPixmap.fromImage(qimg).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def _on_event(self, event: dict) -> None:
        self.log_view.appendPlainText(_fmt_event(event))

    def _on_stop(self) -> None:
        self.allow_box.setChecked(False)
        self.core.emergency_stop("控制台急停按钮")

    def _on_shot(self) -> None:
        try:
            path = self.core.screenshot()
            self.log_view.appendPlainText(f"截图已保存：{path}")
        except RuntimeError as exc:
            self.log_view.appendPlainText(f"截图失败：{exc}")

    def closeEvent(self, event):
        self.frame_timer.stop()
        self.status_timer.stop()
        super().closeEvent(event)
