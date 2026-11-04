"""世界坐标路线图；线条表示访问顺序而非物理跳跃轨迹。"""
import math
from PySide6.QtCore import Qt, QRectF, QEvent, Signal, QTimer
from PySide6.QtGui import QColor, QPen, QBrush, QPainter
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QGraphicsView, QGraphicsScene, QFileDialog
from src.ui.theme import label
from src.ui.route_view import route_view
from src.ui.offline import topology_check


def surface(platform, x):
    for x1, y1, x2, y2 in platform.get("segments", []):
        if x1 <= x <= x2 and x2 > x1:
            return y1 + (x-x1)*(y2-y1)/(x2-x1)
    return None


class MapPanel(QWidget):
    platform_clicked = Signal(float, float)
    def __init__(self):
        super().__init__()
        self._map_signature = None
        self.background = None
        self.last_snapshot = None
        self.selection = []
        self.selection_enabled = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title_row = QHBoxLayout()
        self.title_row.addWidget(label("地图与巡逻路线", "title"), 1)
        layout.addLayout(self.title_row)
        layout.addWidget(label("青色：主环  ·  金色：补环  ·  白色：人物  ·  外圈：下一目标", "muted"))
        row = QHBoxLayout()
        row.setSpacing(8)
        for title, fn in [("适应窗口", self.fit), ("放大", lambda: self.canvas.scale(1.2, 1.2)),
                          ("缩小", lambda: self.canvas.scale(1/1.2, 1/1.2))]:
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        load = QPushButton("加载离线高清图")
        load.clicked.connect(self.load_background)
        row.addWidget(load)
        debug = QPushButton("导航到此平台 · 未接入")
        debug.setEnabled(False)
        debug.setToolTip("调试导航接口未接入；不会发出游戏动作")
        row.addWidget(debug)
        row.addStretch()
        layout.addLayout(row)
        self.scene = QGraphicsScene(self)
        self.canvas = QGraphicsView(self.scene)
        self.canvas.viewport().installEventFilter(self)
        self.canvas.setBackgroundBrush(QColor("#0d1822"))
        self.canvas.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.canvas.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        layout.addWidget(self.canvas, 1)
        self.info = label("暂无路线", "muted")
        layout.addWidget(self.info)
        layout.addWidget(label("离线地图 · 连线表示访问顺序；定位误差约 16px，不代表精确轨迹。", "muted"))

    def load_background(self):
        path, _ = QFileDialog.getOpenFileName(self,"选择 map.json 或 render-report.json","","JSON (*.json)")
        if not path: return
        try:
            from src.ui.map_media import load_scene
            self.background = load_scene(path)
            if self.last_snapshot: self.set_snapshot(self.last_snapshot)
            self.fit()
        except (ValueError,OSError) as exc:
            self.info.setText("地图图片加载失败："+str(exc))

    def eventFilter(self, obj, event):
        if obj is self.canvas.viewport() and self.selection_enabled and event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            pos = self.canvas.mapToScene(event.position().toPoint())
            self.platform_clicked.emit(pos.x(), pos.y())
            return True
        return super().eventFilter(obj, event)

    def fit(self):
        if not self.canvas.sceneRect().isEmpty():
            self.canvas.fitInView(self.canvas.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def set_snapshot(self, snapshot):
        self.last_snapshot = snapshot
        scene = self.canvas.scene()
        scene.clear()
        if self.background:
            pix, origin = self.background
            item = scene.addPixmap(pix); item.setPos(*origin); item.setZValue(-10)
        try:
            topology_check(snapshot.topology)
        except ValueError as exc:
            self.info.setText("地图数据异常：" + str(exc))
            self._map_signature = None
            return
        platforms = {p["id"]: p for p in snapshot.topology.get("platforms", [])}
        if not platforms:
            self.info.setText("暂无地图数据")
            self._map_signature = None
            return
        for pid, platform in platforms.items():
            for x1, y1, x2, y2 in platform["segments"]:
                scene.addLine(x1, y1, x2, y2, QPen(QColor("#719384"), 5))
            x1, y1, *_ = platform["segments"][0]
            text = scene.addText(f"P{pid}")
            text.setDefaultTextColor(QColor("#9aafbf"))
            text.setPos(x1, y1 + 10)
        for x, y1, y2 in snapshot.topology.get("ropes", []):
            scene.addLine(x, y1, x, y2, QPen(QColor("#b89b70"), 3, Qt.PenStyle.DashLine))
        try:
            route = route_view(snapshot.combat)
        except ValueError as exc:
            self.info.setText("路线数据异常：" + str(exc))
            self.fit()
            return
        def location(point):
            platform = platforms.get(point["platform_id"])
            y = surface(platform, point["x"]) if platform else None
            return (point["x"], y) if y is not None else None
        for key, color in [("main", "#63d5b8"), ("tower", "#e5b763")]:
            points = [location(p) for p in route[key]]
            previous = None
            for i, pos in enumerate(points):
                if pos is None:
                    previous = None
                    continue
                x, y = pos
                if previous:
                    scene.addLine(*previous, x, y, QPen(QColor(color), 2, Qt.PenStyle.DashLine))
                marker = scene.addEllipse(-7, -7, 14, 14, QPen(QColor(color)), QBrush(QColor(color)))
                marker.setPos(x, y)
                marker.setToolTip(f"{key} · {i+1}")
                previous = pos
        target = location(route["next"]) if route["next"] else None
        if target:
            scene.addEllipse(target[0]-16, target[1]-16, 32, 32, QPen(QColor("#efffff"), 2))
        pose = snapshot.system.get("pose") or {}
        if pose.get("ok") and not snapshot.perception.get("stale"):
            x, y = pose.get("x"), pose.get("feet_y")
            if all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x, y)):
                marker = scene.addEllipse(-9, -9, 18, 18, QPen(QColor("#ffffff"), 2), QBrush(QColor("#cad8ff")))
                marker.setPos(x, y)
                marker.setData(0, "player")
        previous = None
        picks = [p["pick"] for p in self.selection]
        for i, point in enumerate(picks):
            x,y = point
            scene.addEllipse(x-13,y-13,26,26,QPen(QColor("#e5b763"),3))
            text = scene.addText(str(i+1)); text.setPos(x,y-45); text.setDefaultTextColor(QColor("#e5b763"))
            if previous:
                scene.addLine(*previous,x,y,QPen(QColor("#e5b763"),2,Qt.PenStyle.DotLine))
            previous = point
        if len(picks)>1:
            scene.addLine(*picks[-1],*picks[0],QPen(QColor("#e5b763"),2,Qt.PenStyle.DotLine))
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-80, -80, 80, 80))
        signature = repr(snapshot.topology)
        if signature != self._map_signature:
            self._map_signature = signature
            self.fit()
        next_text = f"P{route['next']['platform_id']} / x={route['next']['x']}" if route["next"] else "暂无"
        self.info.setText(f"阶段：{route['phase'] or '暂无'}  ·  下一点：{next_text}  ·  主环圈数：{route['laps'] if route['laps'] is not None else '暂无'}  ·  跳点：{route['skipped'] if route['skipped'] is not None else '暂无'}")

        patrol = (snapshot.combat.get("sweep") or {}).get("patrol_route")
        if isinstance(patrol, dict):
            self.info.setText(self.info.text() + "\n路线：" + str(patrol.get("name", "暂无")) + (" · 正在返回所选平台" if patrol.get("returning") else " · 路线内巡逻") + " · 偏离次数：" + str(patrol.get("off_route_count", "暂无")))
            single = patrol.get("single")
            if isinstance(single, dict):
                self.info.setText(self.info.text() + "\n" + anchor_line(single))

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self.fit)


ANCHOR_STATES = {"hold": "站定", "recenter": "回站点", "patrol": "巡逻", "chase": "追怪", "flower": "吃花"}


def anchor_line(single):
    """单平台运行状态一行：定点 / 巡逻、当前状态、追怪次数，开了吃花时加上神圣祈祷剩余与吃到次数。"""
    state = ANCHOR_STATES.get(single.get("state"), str(single.get("state", "未知")))
    text = f"单平台：{state} · 追怪 {single.get('chase_count', 0)} 次"
    if single.get("anchor_on", single.get("anchor")):
        text += f" · 回站点 {single.get('recenter_count', 0)} 次"
    flower = single.get("flower_status")
    if isinstance(flower, dict) and flower.get("probing"):
        text += " · 队友不在，正在吃花位探一次"
    elif isinstance(flower, dict) and flower.get("inactive"):
        wait = flower.get("next_probe_s")
        text += " · 神圣祈祷未出现，暂停吃花" + (f"（{wait:.0f} 秒后去吃花位看一次）" if wait is not None else "")
    elif isinstance(flower, dict):
        remaining = flower.get("remaining_s")
        text += (f" · 神圣祈祷剩 {remaining:.0f} 秒" if remaining is not None else " · 神圣祈祷未读到")
        text += f" · 吃到 {flower.get('got', 0)} / 错过 {flower.get('missed', 0)}"
    return text
