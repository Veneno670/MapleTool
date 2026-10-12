"""M7 map-page handoff for HD drafts; never sends a backend command."""
import copy

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QStackedWidget, QFrame

from m7.icons import icon
from m7.patrol_store import check
from m7.theme import label


class RenderRoutePanel(QWidget):
    edit_requested = Signal()

    def __init__(self):
        super().__init__()
        self.route = self.bundle = self.plan = self.canvas = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        row = QHBoxLayout()
        row.addWidget(label("高清巡逻路线", "title"), 1)
        self.edit_btn = QPushButton("打开高清编辑器")
        self.edit_btn.setIcon(icon("map"))
        self.edit_btn.setObjectName("primary")
        self.edit_btn.clicked.connect(self.edit_requested)
        row.addWidget(self.edit_btn)
        layout.addLayout(row)
        self.message = label("选择平台并保存后，路线会自动回到这里。", "muted")
        layout.addWidget(self.message)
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
        empty = label("尚未选择高清路线\n打开高清编辑器，加载地图并选择巡逻平台。", "muted")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.views.addWidget(empty)
        layout.addWidget(self.views, 1)
        row = QHBoxLayout()
        self.fit_btn = QPushButton("适应窗口")
        self.fit_btn.clicked.connect(self.fit)
        self.fit_btn.setEnabled(False)
        row.addWidget(self.fit_btn)
        row.addWidget(label("离线预览 · 滚轮缩放 / 拖动画布 · 箭头表示行进方向", "muted"), 1)
        self.start_btn = QPushButton("用此路线启动 · 未接入")
        self.start_btn.setEnabled(False)
        row.addWidget(self.start_btn)
        layout.addLayout(row)

    def set_selection(self, route, bundle, plan, image):
        check(route)
        ids = tuple(p["platform_id"] for p in route["platforms"])
        if (route["map_id"] != bundle.graph.map_id or route["topology_signature"] != bundle.signature
                or ids != plan.platforms or not plan.closed or plan.error):
            raise ValueError("草稿与高清预览不一致，请重新生成路线")
        if self.canvas is None:
            # Keep normal M7 startup free of production imports. Only the explicit HD flow
            # loads the permitted pure topology/planning modules through RenderCanvas.
            from m7.render_editor import RenderCanvas
            self.canvas = RenderCanvas()
            self.canvas.avoid_caption_overlap = True
            self.canvas.setStyleSheet("QGraphicsView {border:1px solid #395867;}")
            self.views.addWidget(self.canvas)
        self.route, self.bundle, self.plan = copy.deepcopy(route), bundle, plan
        self.canvas.bundle, self.canvas.image, self.canvas.plan = bundle, image, plan
        self.canvas.selected = list(ids)
        self.canvas.single_mode = route["patrol_mode"] == "single"
        self.canvas.active = None
        self.views.setCurrentWidget(self.canvas)
        self.canvas.redraw()
        mode = "单平台往返" if self.canvas.single_mode else "多平台闭环"
        order = " → ".join(f"P{pid}" for pid in ids)
        if not self.canvas.single_mode:
            order += f" → P{ids[0]}"
        self.name.setText("已选路线：" + route["name"])
        self.details.setText(f"地图 {route['map_id']} · {mode} · {order}\n预计每圈 {plan.seconds:.1f} 秒 · {len(plan.actions)} 段动作 · 掉落回归待实测")
        self.message.setText("已保存并选为待用路线 · 真实巡逻启动未接入")
        self.edit_btn.setText("继续编辑路线")
        self.fit_btn.setEnabled(True)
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
