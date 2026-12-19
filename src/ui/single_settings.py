"""单平台的编辑器参数面板（MOB_CHASE §4.11）：追怪、吃花两个开关，工作范围，站点、站位容差、吃花位、吃花提前量。

单平台始终守一个站点，吃花位与站点分开（用户 11-04）：站点平时守，吃花快到期时才去吃花位，吃到再回站点。
两个点的偏移都以工作范围内刷新点最左与最右的中点为 0（没有刷新点时为范围中点，与 patrol_route.patrol_center
一致）；站点偏移 0 即自动（跟着范围走），也可在地图上点击已选平台设定（「点选」选设哪个点）。
只产出路线文件的 anchor（站点）/ chase_on_platform / flower / x_range；端点、自适应容差、自动范围由生产代码
patrol_route 计算。
"""
import math

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QSpinBox, QCheckBox, QFrame, QSizePolicy,
                               QPushButton, QButtonGroup)

from src.ui.theme import label


def _whole(value):
    """偏移取整（四舍五入）。0 点常是 .5（如 P18 的 −222.5），所以位置 = 0 点 + 整数偏移，位置本身不取整；
    否则 round 的「.5 取偶」会让偏移只能是偶数（用户 11-04）。"""
    return int(math.floor(value+.5))


class SingleSettings(QFrame):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        layout.addWidget(label("单平台参数", "section"))
        self.chase = QCheckBox("追怪")
        self.chase.setToolTip("开：看到工作范围里打不到的怪就走过去打，没怪回站点；关：站在站点只打技能框里的怪")
        self.flower = QCheckBox("吃花")
        self.flower.setToolTip("队友神圣祈祷快到期时先去吃花位等着，吃到加成后回站点继续")
        self.merge_steps = QCheckBox("合并相邻台阶")
        self.merge_steps.setToolTip("开：把左右相连、高差在一跳以内且能跳回来的相邻台阶并入追怪范围；"
                                    "关：只守当前平台（如岩浆池旁建议关闭，防止贴边追怪）")
        switches = QHBoxLayout()
        switches.setSpacing(12)
        for box in (self.chase, self.flower):
            switches.addWidget(box)
        switches.addStretch()
        layout.addLayout(switches)
        layout.addWidget(self.merge_steps)
        self.rows = {}

        def row(title, widget, *extra):
            box = QWidget()
            line = QHBoxLayout(box)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            key = label(title, "muted")
            key.setFixedWidth(62)
            line.addWidget(key)
            # 检查器只有约 250px 宽：输入框允许收窄，避免撑出横向滚动。
            widget.setMinimumWidth(70)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, widget.sizePolicy().verticalPolicy())
            line.addWidget(widget, 1)
            for item in extra:
                line.addWidget(item, 1)
            layout.addWidget(box)
            self.rows[widget] = box
            return widget

        def small(button):
            # 与检查器「清空列表」同样的小按钮；可收窄，避免撑出横向滚动
            button.setStyleSheet("font-size:12px;padding:3px 8px;min-height:20px;")
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, button.sizePolicy().verticalPolicy())
            return button

        self.range_left, self.range_right = QSpinBox(), QSpinBox()
        for spin in (self.range_left, self.range_right):
            spin.setRange(-100000, 100000)
            spin.setSingleStep(10)
            spin.setMinimumWidth(0)
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, spin.sizePolicy().verticalPolicy())
            spin.setToolTip("工作范围：只守这一段，宽度不超过 1240px（站在站点整段都看得见）。"
                            "平台不超长时默认整个平台，超长时默认以刷新点中点为中心")
        self.range_auto_btn = small(QPushButton("自动"))
        self.range_auto_btn.setToolTip("恢复自动范围")
        self.range_auto_btn.clicked.connect(self.reset_range)
        # 检查器内容只有约 210px：标题与「自动」一行，左右端两个输入框另起一行
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(label("工作范围", "muted"), 1)
        self.range_auto_btn.setFixedWidth(52)
        self.range_auto_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        head.addWidget(self.range_auto_btn)
        layout.addLayout(head)
        ends = QHBoxLayout()
        ends.setContentsMargins(0, 0, 0, 0)
        ends.setSpacing(6)
        ends.addWidget(self.range_left, 1)
        ends.addWidget(label("→", "muted"))
        ends.addWidget(self.range_right, 1)
        layout.addLayout(ends)

        def offset_spin(tip):
            spin = QSpinBox()
            spin.setRange(-5000, 5000)
            spin.setSuffix(" px")
            spin.setToolTip(tip)
            spin.setEnabled(False)
            return spin

        self.station = row("站点", offset_spin(
            "偏移：0 = 工作范围内刷新点最左与最右的中点（没有刷新点时为范围中点，跟着范围自动变）；"
            "负数向左、正数向右。也可在地图上点击已选平台上的位置设定"))
        self.tolerance = row("站位容差", QSpinBox())
        # 0 表示按平台长度自动计算（patrol_route.auto_tolerance）；站点与吃花位共用。
        self.tolerance.setRange(0, 200)
        self.tolerance.setSingleStep(5)
        self.tolerance.setSpecialValueText("自动")
        self.tolerance.setToolTip("站点与吃花位共用；0 = 按范围长度自动计算；手动填写不能超过技能半宽-30px")
        self.tolerance.setSuffix(" px")
        self.point = row("吃花位", offset_spin(
            "吃花位偏移，0 点同站点；神圣祈祷快到期时才走过来等，吃到后回站点。也可在地图上点击设定"))
        self.lead = row("吃花提前", QSpinBox())
        self.lead.setRange(5, 60)
        self.lead.setSuffix(" 秒")
        self.lead.setToolTip("神圣祈祷剩余不到这么多秒（再加上走到吃花位的时间）就去吃花位等")
        self.pick_station, self.pick_flower = small(QPushButton("站点")), small(QPushButton("吃花位"))
        self.pick_group = QButtonGroup(self)
        for button in (self.pick_station, self.pick_flower):
            button.setCheckable(True)
            self.pick_group.addButton(button)
        self.pick_station.setChecked(True)
        self.pick_station.setToolTip("在地图上点击已选平台：设站点")
        self.pick_flower.setToolTip("在地图上点击已选平台：设吃花位")
        pick_label = label("地图点选", "muted")
        pick_label.setFixedWidth(62)
        pick_row = QWidget()
        line = QHBoxLayout(pick_row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(pick_label)
        line.addWidget(self.pick_station, 1)
        line.addWidget(self.pick_flower, 1)
        layout.addWidget(pick_row)
        self.summary = label("选择平台后显示站点与追怪范围", "muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self._center = None            # 偏移 0 对应的世界 x；选平台后由编辑器给出
        self._station = None           # 手动站点世界 x；None = 自动（刷新点中点）
        self._x = None                 # 吃花位世界 x
        self._pending_offset = 0.      # 旧定点路线 offset_px：拿到中点后换算成站点 x
        self._flower_follows = False   # 旧定点路线没有 flower.x：吃花位就是站点
        self._auto_range = None        # 编辑器算出的自动范围；与输入框一致时路线不写 x_range
        self._range = None             # 用户改过的范围
        self.set_route("single", None, None, None)
        self.station.valueChanged.connect(self._station_changed)
        self.point.valueChanged.connect(self._offset_changed)
        self.range_left.valueChanged.connect(self._range_changed)
        self.range_right.valueChanged.connect(self._range_changed)
        self.flower.toggled.connect(self._flower_toggled)
        for signal in (self.chase.toggled, self.merge_steps.toggled, self.tolerance.valueChanged, self.lead.valueChanged):
            signal.connect(self._changed)

    def _changed(self, *_):
        self._sync()
        self.changed.emit()

    def _flower_toggled(self, checked):
        # 勾上吃花时默认从站点出发设吃花位，地图点选也切到吃花位；取消时点选回到站点
        if checked and self._x is None:
            self._x = self.station_x
        (self.pick_flower if checked else self.pick_station).setChecked(True)
        self._show_offset()
        self._changed()

    def _station_changed(self, value):
        if self._center is not None:
            self._station = None if value == 0 else self._center+value
        self._changed()

    def _offset_changed(self, value):
        if self._center is not None:
            self._x = self._center+value
            self._flower_follows = False
        self._changed()

    def _range_changed(self, *_):
        value = (float(self.range_left.value()), float(self.range_right.value()))
        self._range = None if value == self._auto_range else value
        self._changed()

    def _show_offset(self):
        for spin, x in ((self.station, self._station), (self.point, self.flower_x)):
            spin.blockSignals(True)
            spin.setEnabled(self._center is not None)
            spin.setValue(0 if self._center is None or x is None else _whole(x-self._center))
            spin.blockSignals(False)

    def _show_range(self):
        value = self._range or self._auto_range
        for spin, v in zip((self.range_left, self.range_right), value or (0, 0)):
            spin.blockSignals(True)
            spin.setValue(int(round(v)))
            spin.setEnabled(value is not None)
            spin.blockSignals(False)
        self.range_auto_btn.setEnabled(self._range is not None)

    def set_center(self, center):
        """选中平台（或改范围）后设定偏移的 0 点；旧路线的站点偏移在这里换算成 x。"""
        self._center = center
        if center is not None and self._pending_offset:
            self._station, self._pending_offset = center+self._pending_offset, 0.
        if center is not None and self.flower.isChecked() and self._x is None and not self._flower_follows:
            self._x = self.station_x
        self._show_offset()

    def set_auto_range(self, value):
        """编辑器按平台与刷新点算出的自动范围 (lo, hi)；没选平台时 None。"""
        self._auto_range = None if value is None else (float(value[0]), float(value[1]))
        self._show_range()

    def reset_range(self):
        self._range = None
        self._show_range()
        self._changed()

    def reset_point(self):
        """换平台：旧平台上的站点、吃花位和范围作废，回到新平台的默认值。"""
        self._station, self._x, self._pending_offset, self._range = None, None, 0., None
        self._flower_follows = False

    @property
    def x_range(self):
        """写进路线的工作范围；用的是自动范围时为 None（控制台按同一规则重新算）。"""
        return None if self._range is None else list(self._range)

    def _sync(self):
        flower = self.flower.isChecked()
        for widget in (self.point, self.lead):
            self.rows[widget].setVisible(flower)
        self.pick_flower.setVisible(flower)

    @property
    def needs_point(self):
        """勾了吃花：保存前必须有吃花位。"""
        return self.flower.isChecked()

    @property
    def station_x(self):
        """站点世界 x：手动值，或偏移 0 点（自动）。"""
        x = self._station if self._station is not None else self._center
        return None if x is None else float(x)

    @property
    def flower_x(self):
        x = self.station_x if self._flower_follows else self._x
        return None if x is None else float(x)

    point_x = flower_x

    @property
    def pick_target(self):
        return "flower" if self.flower.isChecked() and self.pick_flower.isChecked() else "station"

    def set_point(self, x):
        """地图点选：按「地图点选」设站点或吃花位；落到整数偏移上，与输入框一致。"""
        if x is not None and self._center is not None:
            x = self._center+_whole(x-self._center)
        if self.pick_target == "flower":
            self._x, self._flower_follows = (None if x is None else float(x)), False
        else:
            self._station = None if x is None else float(x)
        self._show_offset()
        self._changed()

    @property
    def merge_steps_enabled(self):
        return self.merge_steps.isChecked()

    def mode(self):
        return "single"

    def route_fields(self):
        """(patrol_mode, anchor, chase_on_platform, flower)，与路线文件字段一致：anchor 只放手动站点与容差。"""
        anchor = {}
        if self._station is not None:
            anchor["x"] = self.station_x
        if self.tolerance.value():
            anchor["tolerance_px"] = self.tolerance.value()
        flower = None
        if self.flower.isChecked():
            flower = {"enabled": True, "lead_s": self.lead.value()}
            if self.flower_x is not None:
                flower["x"] = self.flower_x
        return "single", anchor or None, self.chase.isChecked(), flower

    def set_route(self, mode, anchor, chase, flower, x_range=None, merge_steps=None):
        widgets = (self.chase, self.flower, self.merge_steps, self.station, self.point, self.tolerance, self.lead)
        for widget in widgets:
            widget.blockSignals(True)
        anchor, flower = anchor or {}, flower or {}
        self.chase.setChecked(chase is not False)       # 旧路线没有这个字段：按开
        self.merge_steps.setChecked(merge_steps is not False)  # 旧路线没有这个字段：按开
        self.flower.setChecked(bool(flower.get("enabled")))
        (self.pick_flower if self.flower.isChecked() else self.pick_station).setChecked(True)
        self._station = None if anchor.get("x") is None else float(anchor["x"])
        # 旧定点路线没有 x：按原规则「中点 + offset_px」换算，保存时写成 x
        self._pending_offset = float(anchor.get("offset_px") or 0.) if self._station is None else 0.
        if self._center is not None and self._pending_offset:
            self._station, self._pending_offset = self._center+self._pending_offset, 0.
        self._x = None if flower.get("x") is None else float(flower["x"])
        # 旧定点路线（anchor 模式）的吃花位就是定点
        self._flower_follows = self.flower.isChecked() and self._x is None and mode == "anchor"
        self._show_offset()
        self.tolerance.setValue(int(round(anchor.get("tolerance_px") or flower.get("tolerance_px") or 0)))
        self.lead.setValue(int(round(flower.get("lead_s") or 15)))
        self._range = None if x_range is None else (float(x_range[0]), float(x_range[1]))
        self._show_range()
        for widget in widgets:
            widget.blockSignals(False)
        self._sync()

    def _offset_text(self, x):
        # 与偏移输入框同一取整，避免 +154.5 / 154 不一致
        return "" if self._center is None else f"（偏移 {_whole(x-self._center):+d}）"

    def show_plan(self, summary, error=""):
        if error:
            self.summary.setText("预览未通过：" + error)
            return
        if not summary:
            self.summary.setText("选择平台后显示站点与追怪范围")
            return
        left, right = summary["endpoints"][0], summary["endpoints"][-1]
        lo, hi = summary["bounds"]
        lines = [f"工作范围 {lo:g} ↔ {hi:g}（{hi-lo:g} px）" + ("，平台超长已自动限定" if summary.get("range_auto") else "")]
        tol = f"{summary['tolerance_px']:g} px" + ("（自动）" if summary.get("auto_tolerance") else "")
        point_source = summary.get("point_source")
        if point_source == "spawn_center":
            source = "刷新点中点"
        elif point_source == "spawn_avoid":
            moved = summary["x"]-(summary.get("spawn_center_x") or summary["x"])
            source = f"刷新点中点压在刷新点上，挪开 {moved:+.0f} px，离刷新点 {summary.get('spawn_clearance_px') or 0:g} px"
        else:
            source = self._offset_text(summary["x"]).strip("（）")
        lines.append(f"站点 X {summary['x']:g}" + (f"（{source}）" if source else "") + f" · 容差 ±{tol}")
        if summary.get("station_note"):
            lines.append("注意：" + summary["station_note"])
        if summary.get("flower_x") is not None:
            lines.append(f"吃花位 X {summary['flower_x']:g}{self._offset_text(summary['flower_x'])}")
        lines.append(f"追怪范围 {left:g} ↔ {right:g}，没怪回站点" if summary.get("chase_on_platform")
                     else "不追怪：站在站点只打技能框里的怪")
        for step in summary.get("merged_steps") or ():
            side = "右侧" if step["side"] == "right" else "左侧"
            lines.append(f"合并 P{step['platform_id']}（{side}相连，低 {step['drop_px']:g} px）：掉下去不算跌落")
        if summary.get("flower"):
            lines.append(f"吃花：神圣祈祷剩 {summary['flower']['lead_s']:g} 秒 + 走过去的时间时去吃花位等，吃到回站点")
        self.summary.setText("\n".join(lines))


def describe(summary):
    """控制台/总览一行摘要。"""
    if not summary:
        return ""
    parts = [f"站点 X {summary['x']:g}" if summary.get("x") is not None else "单平台"]
    parts.append("追怪" if summary.get("chase_on_platform") else "不追怪")
    if summary.get("flower"):
        parts.append(f"吃花 X {summary['flower_x']:g}" if summary.get("flower_x") is not None else "吃花")
    return " · ".join(parts)
