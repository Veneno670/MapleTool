"""M7 map-page handoff for HD drafts; never sends a backend command."""
import copy

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QStackedWidget,
    QFrame, QComboBox, QInputDialog, QMessageBox)

from src.ui.icons import icon
from src.ui.patrol_store import check
from src.ui.theme import label
from src.ui.route_demo import RouteDemo
from src.ui.anchor_settings import describe


class RenderRoutePanel(QWidget):
    edit_requested = Signal()
    load_requested = Signal(object)
    refresh_requested = Signal()
    rename_requested = Signal(object, str)
    delete_requested = Signal(object)
    start_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.route = self.bundle = self.plan = self.canvas = None
        self.catalog = {}
        self.invalid_identity = None
        self.manage_enabled = False
        self.read_only = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("高清巡逻路线", "title"), 1)
        self.edit_btn = QPushButton("打开高清编辑器")
        self.edit_btn.setIcon(icon("map"))
        self.edit_btn.setObjectName("primary")
        self.edit_btn.clicked.connect(self.edit_requested)
        row.addWidget(self.edit_btn)
        layout.addLayout(row)

        self.message = label("选择平台并保存后，路线会自动回到这里。", "muted")
        layout.addWidget(self.message)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.saved_box = QComboBox()
        self.saved_box.setMinimumContentsLength(8)
        self.saved_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(self.saved_box, 1)
        self.load_btn = QPushButton("载入")
        self.refresh_btn = QPushButton("刷新")
        self.rename_btn = QPushButton("重命名")
        self.delete_btn = QPushButton("删除")
        self.load_btn.clicked.connect(lambda: self.load_requested.emit(self.saved_box.currentData()))
        self.refresh_btn.clicked.connect(self.refresh_requested)
        self.rename_btn.clicked.connect(self.ask_rename)
        self.delete_btn.clicked.connect(self.ask_delete)
        self.saved_box.currentIndexChanged.connect(self.update_manage_controls)
        for button in (self.load_btn, self.refresh_btn, self.rename_btn, self.delete_btn):
            row.addWidget(button)
        layout.addLayout(row)
        card = QFrame()
        card.setObjectName("card")
        summary = QVBoxLayout(card)
        summary.setContentsMargins(16, 12, 16, 12)
        self.name = label("尚未选择路线", "section")
        self.details = label("单平台往返 / 多平台闭环 · 草稿仅保存在 M7", "muted")
        summary.addWidget(self.name)
        summary.addWidget(self.details)
        layout.addWidget(card)
        self.views = QStackedWidget()
        self.empty = label("尚未选择高清路线\n打开高清编辑器，加载地图并选择巡逻平台。", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.views.addWidget(self.empty)
        layout.addWidget(self.views, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.fit_btn = QPushButton("适应窗口")
        self.fit_btn.clicked.connect(self.fit)
        self.fit_btn.setEnabled(False)
        row.addWidget(self.fit_btn)
        row.addWidget(label("离线预览 · 滚轮缩放 / 拖动画布 · 箭头表示行进方向", "muted"), 1)
        self.start_btn = QPushButton("用此路线启动巡逻")
        self.start_btn.setIcon(icon("player-play"))
        self.start_btn.setToolTip("通过桥接让管理员控制台按此路线启动；需已保存且控制台允许控制")
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self._request_start)
        row.addWidget(self.start_btn)
        layout.addLayout(row)

        self.demo = RouteDemo()
        self.demo.frame_changed.connect(self._demo_frame)
        layout.addWidget(self.demo)

    def _demo_frame(self, frame):
        if self.canvas:
            self.canvas.set_demo_frame(frame)

    def _request_start(self):
        if self.route:
            self.start_requested.emit(self.route["name"])

    def set_start_enabled(self, enabled):
        self.start_btn.setEnabled(bool(enabled))

    def set_catalog(self, routes, selected=None):
        selected = selected or self.saved_box.currentData()
        self.catalog = {(r["map_id"],r["name"]):r for r in routes}
        self.saved_box.blockSignals(True)
        self.saved_box.clear()
        self.saved_box.addItem("选择已保存的高清路线", None)
        for identity, route in self.catalog.items():
            mode = {"single": "单平台", "anchor": "定点"}.get(route["patrol_mode"], "多平台")
            status = "失效" if identity == self.invalid_identity else ("已选" if self.route and identity == (self.route["map_id"],self.route["name"]) and self.plan else "待校验")
            self.saved_box.addItem(f"[{route['map_id']}] {route['name']} · {mode} · {status}", identity)
        index = next((i for i in range(self.saved_box.count()) if self.saved_box.itemData(i) == selected), 0)
        self.saved_box.setCurrentIndex(max(0,index))
        self.saved_box.blockSignals(False)
        self.update_manage_controls()

    def set_manage_enabled(self, enabled):
        self.manage_enabled = enabled
        self.update_manage_controls()

    def update_manage_controls(self, *_):
        self.saved_box.setEnabled(self.manage_enabled)
        self.refresh_btn.setEnabled(self.manage_enabled)
        selected = self.saved_box.currentData() is not None
        for button in (self.load_btn, self.rename_btn, self.delete_btn):
            button.setEnabled(self.manage_enabled and selected)

    def ask_rename(self):
        identity = self.saved_box.currentData()
        if not self.manage_enabled or not identity:
            return
        name, ok = QInputDialog.getText(self, "重命名路线", "新路线名称", text=identity[1])
        if ok:
            self.rename_requested.emit(identity, name.strip())

    def ask_delete(self):
        identity = self.saved_box.currentData()
        if not self.manage_enabled or not identity:
            return
        answer = QMessageBox.question(self, "删除路线", f"删除地图 {identity[0]} 的路线“{identity[1]}”？\n将保留可恢复副本。")
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_requested.emit(identity)

    def invalidate_selection(self, message, identity=None):
        self.demo.set_plan(None)
        self.plan = None
        self.invalid_identity = identity or ((self.route["map_id"],self.route["name"]) if self.route else None)
        self.views.setCurrentIndex(0)
        self.empty.setText("路线需要重新校验\n" + message)
        self.message.setText("路线失效：" + message)
        self.name.setText("待校验路线：" + self.route["name"] if self.route else "路线未载入")
        self.details.setText("旧预览已隐藏；请重新载入或进入编辑器重新选择平台。")
        self.fit_btn.setEnabled(False)
        # 预览已失效就不能再启动：必须重新校验通过后按钮才恢复。
        self.start_btn.setEnabled(False)

    def clear_selection(self):
        self.demo.set_plan(None)
        self.route = self.bundle = self.plan = None
        self.invalid_identity = None
        self.views.setCurrentIndex(0)
        self.empty.setText("尚未选择高清路线\n载入已有草稿，或打开高清编辑器创建路线。")
        self.name.setText("尚未选择路线")
        self.details.setText("单平台往返 / 多平台闭环 · 草稿仅保存在 M7")
        self.edit_btn.setText("打开高清编辑器")
        self.fit_btn.setEnabled(False)
        self.start_btn.setEnabled(False)

    def set_selection(self, route, bundle, plan, image):
        check(route)
        ids = tuple(p["platform_id"] for p in route["platforms"])
        if (route["map_id"] != bundle.graph.map_id or route["topology_signature"] != bundle.signature
                or ids != plan.platforms or not plan.closed or plan.error):
            raise ValueError("草稿与高清预览不一致，请重新生成路线")
        if self.canvas is None:
            # Keep normal M7 startup free of production imports. Only the explicit HD flow
            # loads the permitted pure topology/planning modules through RenderCanvas.
            from src.ui.render_editor import RenderCanvas
            self.canvas = RenderCanvas()
            self.canvas.avoid_caption_overlap = True
            self.canvas.setStyleSheet("QGraphicsView {border:1px solid #395867;}")
            self.views.addWidget(self.canvas)
        self.route, self.bundle, self.plan = copy.deepcopy(route), bundle, plan
        self.invalid_identity = None
        self.canvas.bundle, self.canvas.image, self.canvas.plan = bundle, image, plan
        self.canvas.selected = list(ids)
        self.canvas.single_mode = route["patrol_mode"] in ("single", "anchor")
        self.canvas.anchor = plan.anchor if route["patrol_mode"] == "anchor" else None
        self.canvas.active = None
        self.demo.set_plan(plan)
        self.views.setCurrentWidget(self.canvas)
        self.canvas.redraw()
        mode = ("单平台定点" if route["patrol_mode"] == "anchor" else
                "单平台往返" if self.canvas.single_mode else "多平台闭环")
        order = " → ".join(f"P{pid}" for pid in ids)
        if not self.canvas.single_mode:
            order += f" → P{ids[0]}"
        self.name.setText("已选路线：" + route["name"])
        self.details.setText(f"地图 {route['map_id']} · {mode} · {order}\n预计每圈 {plan.seconds:.1f} 秒 · {len(plan.actions)} 段动作 · 掉落回归待实测"
                             + (f"\n{describe(plan.anchor)}" if route["patrol_mode"] == "anchor" else ""))
        self.message.setText("已保存并选为待用路线 · 可通过桥接启动真实巡逻")
        self.edit_btn.setText("继续编辑路线")
        self.fit_btn.setEnabled(True)
        self.start_btn.setEnabled(not self.read_only)
        QTimer.singleShot(0, self.fit)

    def fit(self):
        if self.canvas:
            self.canvas.fit()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.fit)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self.fit)
