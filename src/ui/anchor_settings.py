"""单平台定点（M8）的编辑器参数面板：间隔（倍数/固定秒数）、巡逻圈数、容差、同平台小步追开关。

只产出路线文件的 anchor 字段；站位点、自适应容差与间隔换算由生产代码 patrol_route.anchor_plan 计算。
"""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QSpinBox, QCheckBox, QFrame, QSizePolicy

from src.ui.theme import label

DEFAULTS = {"interval_factor": 10, "interval_s": None, "sweep_laps": 1, "tolerance_px": None,
            "chase_on_platform": False, "offset_px": 0}


class AnchorSettings(QFrame):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        layout.addWidget(label("定点参数", "section"))

        self.rows = {}

        def row(title, widget):
            box = QWidget()
            line = QHBoxLayout(box)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            key = label(title, "muted")
            key.setFixedWidth(62)
            line.addWidget(key)
            # 检查器只有约 250px 宽：输入框允许收窄，避免撑出横向滚动。
            widget.setMinimumWidth(90)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, widget.sizePolicy().verticalPolicy())
            line.addWidget(widget, 1)
            layout.addWidget(box)
            self.rows[widget] = box
            return widget

        self.offset = row("定点偏移", QSpinBox())
        self.offset.setRange(-100000, 100000)
        self.offset.setSuffix(" px")
        self.offset.setToolTip("相对自动定点：负数向左、正数向右，0 恢复自动位置；超出可走范围时预览会提示")
        self.interval_mode = row("巡逻间隔", QComboBox())
        self.interval_mode.addItem("倍数×往返", "factor")
        self.interval_mode.addItem("固定秒数", "fixed")
        # 整数输入：与主题已有的 QSpinBox 样式一致，倍数/秒数也不需要小数。
        self.factor = row("倍数", QSpinBox())
        self.factor.setRange(1, 100)
        self.factor.setSuffix(" 倍")
        self.seconds = row("固定秒数", QSpinBox())
        self.seconds.setRange(10, 3600)
        self.seconds.setSingleStep(5)
        self.seconds.setSuffix(" 秒")
        self.laps = row("巡逻圈数", QSpinBox())
        self.laps.setRange(1, 20)
        self.laps.setSuffix(" 圈")
        self.tolerance = row("站位容差", QSpinBox())
        # 0 表示按平台长度自动计算（patrol_route.auto_tolerance）。
        self.tolerance.setRange(0, 200)
        self.tolerance.setSingleStep(5)
        self.tolerance.setSpecialValueText("自动")
        self.tolerance.setToolTip("0 = 按平台长度自动计算；手动填写不能超过技能半宽-30px")
        self.tolerance.setSuffix(" px")
        self.chase = QCheckBox("同平台小步追")
        self.chase.setToolTip("打开后，同一平台上技能打不到的怪会走过去打，打完回定点；关闭时等定时巡逻再清")
        layout.addWidget(self.chase)
        self.summary = label("选择平台后显示定点位置与巡逻间隔", "muted")
        layout.addWidget(self.summary)
        self.set_values(None)
        for signal in (self.interval_mode.currentIndexChanged, self.factor.valueChanged, self.seconds.valueChanged,
                       self.laps.valueChanged, self.tolerance.valueChanged, self.chase.toggled,
                       self.offset.valueChanged):
            signal.connect(self._changed)

    def _changed(self, *_):
        self._sync()
        self.changed.emit()

    def _sync(self):
        fixed = self.interval_mode.currentData() == "fixed"
        # 只显示当前间隔方式对应的输入框，避免误以为两个都生效。
        self.rows[self.factor].setVisible(not fixed)
        self.rows[self.seconds].setVisible(fixed)

    def values(self):
        fixed = self.interval_mode.currentData() == "fixed"
        return {"x": None, "offset_px": self.offset.value(), "interval_factor": self.factor.value(),
                "interval_s": self.seconds.value() if fixed else None,
                "sweep_laps": self.laps.value(),
                "tolerance_px": self.tolerance.value() or None,
                "chase_on_platform": self.chase.isChecked()}

    def set_values(self, anchor):
        values = dict(DEFAULTS, **{k: v for k, v in (anchor or {}).items() if v is not None})
        widgets = (self.interval_mode, self.factor, self.seconds, self.laps, self.tolerance, self.chase, self.offset)
        for widget in widgets:
            widget.blockSignals(True)
        self.interval_mode.setCurrentIndex(1 if (anchor or {}).get("interval_s") is not None else 0)
        self.factor.setValue(int(round(values["interval_factor"])))
        self.seconds.setValue(int(round(values["interval_s"] or 60)))
        self.laps.setValue(int(values["sweep_laps"]))
        self.tolerance.setValue(int(round(values["tolerance_px"] or 0)))
        self.chase.setChecked(bool(values["chase_on_platform"]))
        self.offset.setValue(int(values['offset_px']))
        for widget in widgets:
            widget.blockSignals(False)
        self._sync()

    def show_plan(self, summary, error=""):
        if error:
            self.summary.setText("预览未通过：" + error)
            return
        if not summary:
            self.summary.setText("选择平台后显示定点位置与巡逻间隔")
            return
        tol = f"{summary['tolerance_px']:g} px" + ("（自动）" if summary.get("auto_tolerance") else "")
        lines = [f"定点 X {summary['x']:g} · 容差 ±{tol}"]
        offset = summary.get('offset_px', 0)
        lines.append(f"自动定点偏移 {offset:+g} px（负左正右）")
        if summary.get("interval_s") is None:
            lines.append("平台较短，站在定点即可覆盖，不做定时巡逻")
        else:
            how = ("固定" if summary["interval_source"] == "fixed"
                   else f"{summary['interval_factor']:g} × 往返 {summary['loop_seconds']:.1f} 秒")
            lines.append(f"每 {summary['interval_s']:.1f} 秒巡逻 {summary['sweep_laps']} 圈（{how}）")
        self.summary.setText("\n".join(lines))


def describe(summary):
    """控制台/总览一行摘要。"""
    if not summary:
        return ""
    interval = summary.get("interval_s")
    every = f"每 {interval:.0f} 秒巡逻 {summary['sweep_laps']} 圈" if interval is not None else "不定时巡逻"
    return f"定点 X {summary['x']:g} ±{summary['tolerance_px']:g}px · {every}"
