"""离线平台选择与路线保存；真实导航能力未接入。"""
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QListWidget, QListWidgetItem, QLineEdit, QPushButton, QCheckBox
from src.ui.theme import label
from src.ui.patrol_store import validate_route, signature
from src.ui.map_panel import surface


class PatrolEditor(QWidget):
    start_requested = Signal(object)
    selection_changed = Signal(list)

    def __init__(self, backend):
        super().__init__()
        self.backend, self.snapshot = backend, None
        self._signature, self.saved = None, None
        layout = QVBoxLayout(self); layout.setContentsMargins(0,0,0,0)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.mode = QComboBox()
        for name, key in [("全图巡逻", "full"),("固定平台", "single"),("多平台闭环", "multi")]:
            self.mode.addItem(name,key)
        self.pick_box = QCheckBox("在地图上点选平台")
        self.name = QLineEdit("我的离线路线"); self.name.setMaxLength(64)
        row.addWidget(self.mode); row.addWidget(self.pick_box); row.addWidget(self.name)
        layout.addLayout(row)
        self.selection = QListWidget(); self.selection.setMaximumHeight(65)
        self.selection.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        layout.addWidget(self.selection)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.saved_box = QComboBox(); row.addWidget(self.saved_box)
        load = QPushButton("载入路线"); load.clicked.connect(self.load); row.addWidget(load)
        remove = QPushButton("移除选中"); remove.clicked.connect(self.remove); row.addWidget(remove)
        self.save_btn = QPushButton("保存路线"); self.save_btn.clicked.connect(self.save); row.addWidget(self.save_btn)
        self.start_btn = QPushButton("用此路线模拟启动"); self.start_btn.clicked.connect(self.start); row.addWidget(self.start_btn)
        layout.addLayout(row)
        self.info = label("全图模式沿用 sweep；固定/多平台为离线编辑，真实执行接口开发中。", "muted"); layout.addWidget(self.info)
        self.mode.currentIndexChanged.connect(self.clear)
        self.name.textChanged.connect(self.changed)
        self.selection.model().rowsMoved.connect(self.changed)

    def set_editable(self, enabled):
        self.setEnabled(enabled)

    def set_snapshot(self, snapshot):
        self.snapshot = snapshot
        identity = (snapshot.system.get("map_id"), signature(snapshot.topology))
        if self._signature != identity:
            self._signature = identity; self.clear(); self.refresh()

    def refresh(self):
        self.saved_box.clear()
        for route in self.backend.list_patrol_routes():
            self.saved_box.addItem(route["name"])

    def clear(self):
        self.selection.clear(); self.saved = None
        self.pick_box.setChecked(self.mode.currentData() != "full")
        self.changed()

    def changed(self, *args):
        self.saved = None
        self.selection_changed.emit(self.points())
        self.info.setText("路线已更改，请保存并校验；连线只表示访问顺序，耗时暂无。")

    def points(self):
        return [self.selection.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.selection.count())]

    def add(self, point):
        item = QListWidgetItem(f"P{point['platform_id']} · x={point['pick'][0]:.0f}")
        item.setData(Qt.ItemDataRole.UserRole, point); self.selection.addItem(item)

    def pick(self, x, y):
        if not self.isEnabled() or not self.snapshot or self.mode.currentData() == "full":
            return
        hits = []
        for p in self.snapshot.topology.get("platforms", []):
            sy = surface(p,x)
            if sy is not None and abs(sy-y) <= 24:
                hits.append((abs(sy-y),p["id"],sy))
        if not hits:
            self.info.setText("未点中平台，请靠近平台线点选。")
            return
        _, pid, sy = min(hits)
        if self.mode.currentData() == "single":
            self.selection.clear()
        if pid not in [p["platform_id"] for p in self.points()]:
            self.add({"platform_id": pid, "pick": [x,sy], "x_range": None})
        self.changed()

    def remove(self):
        self.selection.takeItem(self.selection.currentRow()); self.changed()

    def route(self):
        return {"version":1,"name":self.name.text().strip(),"map_id":self.snapshot.system["map_id"],"patrol_mode":self.mode.currentData(),"topology_signature":signature(self.snapshot.topology),"platforms":self.points()}

    def save(self):
        try:
            route = self.route(); result = validate_route(route,self.snapshot.topology,self.snapshot.system["map_id"])
            self.backend.save_patrol_route(route); self.refresh(); self.saved = route["name"]
            self.info.setText("已保存离线路线 · " + result["message"])
        except (ValueError,RuntimeError,OSError,KeyError) as exc:
            self.info.setText("未保存："+str(exc))

    def load(self):
        route = next((r for r in self.backend.list_patrol_routes() if r["name"] == self.saved_box.currentText()), None)
        if route:
            try:
                validate_route(route,self.snapshot.topology,self.snapshot.system["map_id"])
                self.mode.setCurrentIndex(self.mode.findData(route["patrol_mode"]))
                self.name.setText(route["name"]); self.selection.clear()
                for point in route["platforms"]: self.add(point)
                self.changed(); self.saved = route["name"]
            except ValueError as exc: self.info.setText(str(exc))

    def start(self):
        if self.mode.currentData() == "full":
            self.start_requested.emit(None)
        elif self.saved:
            try:
                result = validate_route(self.route(),self.snapshot.topology,self.snapshot.system["map_id"])
                if not result["verified"]: raise ValueError(result["message"])
                self.start_requested.emit(self.saved)
            except ValueError as exc: self.info.setText(str(exc))
        else:
            self.info.setText("请先保存有效路线")
