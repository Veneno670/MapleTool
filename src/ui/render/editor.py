"""Standalone native HD patrol editor. Reads map assets, writes M7 drafts only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
import time

from PySide6.QtCore import Qt, Signal, QRectF, QTimer
from PySide6.QtWidgets import (QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QPushButton, QLineEdit, QListWidget, QListWidgetItem,
    QAbstractItemView, QFileDialog, QButtonGroup, QTabWidget, QFrame, QScrollArea, QComboBox,
    QCheckBox, QSpinBox)

from src.ui.map_media import load_scene
from src.ui.patrol_store import PatrolStore, check
from src.ui.render.routes import load_bundle, generate, ACTION_NAMES
from src.ui.theme import STYLE, label
from src.ui.icons import icon
from src.ui.render.canvas import RenderCanvas
from src.ui.render.route_demo import RouteDemo
from src.ui.single_settings import SingleSettings

MODES = ("single", "multi")        # 按钮顺序；单平台一律存为 single（旧 anchor 路线照常读入）
DEFAULT_NAMES = {"single": "单平台路线", "multi": "多平台路线"}


def guard_lines(plan):
    """防击落内缩说明：只列实际内缩的端。"""
    lines = []
    for g in getattr(plan, "guards", ()):
        for side, name in (("left", "左"), ("right", "右")):
            end = g[side]
            if end["inset"]:
                lines.append(f"P{g['platform_id']}{name}端内缩 {end['inset']:g}px：{end['reason']}")
    return ("\n防击落：\n" + "\n".join(lines)) if lines else "\n防击落：无需内缩"


class RenderEditor(QMainWindow):
    route_saved = Signal(object, object, object)
    route_deleted = Signal(object)
    closed = Signal()

    def __init__(self, paths, map_path=None, *, parent=None, return_to_main=False, data_root=None, embedded=False, startup=None):
        super().__init__(parent)
        self.startup_config = startup
        self.return_to_main = return_to_main
        self.embedded = embedded
        self._closed = False
        self._just_picked_pid = None
        self._multi_flower = None  # (platform_id, x)
        self.setWindowTitle("MapleTool · 高清巡逻编辑器")
        self.resize(1280, 800)
        self.setMinimumSize(1080, 720)
        self.setStyleSheet(
            STYLE
            + "QMainWindow {background:#161618;} "
            "QGraphicsView {border:1px solid #323238; border-radius:10px;} "
            "QPushButton:checked {background:#1D3557; border:1px solid #0A84FF; color:#FFFFFF; font-weight:600;} "
            "QListWidget::item {padding:12px; margin:4px; border:1px solid #323238; background:#1E1E23; border-radius:8px;} "
            "QTabWidget::pane {border:1px solid #323238; border-radius:8px;} "
            "QTabBar::tab {background:#222227; padding:8px 14px; border-top-left-radius:6px; border-top-right-radius:6px;} "
            "QTabBar::tab:selected {color:#0A84FF; font-weight:600;} "
            "QScrollBar:horizontal {background:transparent; height:8px;} "
            "QScrollBar::handle:horizontal {background:#48484F; min-width:28px; border-radius:3px;} "
            "QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {width:0;} "
            "QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal {background:transparent;}"
        )
        self.store = PatrolStore(paths, data_root)
        self.root_dir = Path(__file__).resolve().parents[3]
        self._saved_name = None
        self.render_source = None
        self._loaded_identity = self._loaded_revision = None
        self._map_stamp = None
        self._demo_source_check = 0.
        self.bundle = None
        self.plan = None
        self.revision = 0
        self.future = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="m7-route-preview")
        self.import_future = None
        self.import_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="m7-map-import")
        self.root = QWidget()
        self.setCentralWidget(self.root)
        outer = QVBoxLayout(self.root)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(16)
        header = QHBoxLayout()
        header.setSpacing(8)
        title = label("MapleTool  ·  高清巡逻编辑器", "hero")
        title.setTextFormat(Qt.TextFormat.RichText)
        title.setText('Maple<span style="color:#0A84FF">Tool</span>  ·  高清巡逻编辑器')
        title.setWordWrap(False)
        header.addWidget(title)
        badge = label("离线预览", "badge")
        badge.setToolTip("路线规划与预览离线完成；保存后可由管理员控制台启动真实巡逻")
        badge.setFixedWidth(104)
        badge.setWordWrap(False)
        header.addWidget(badge)
        header.addStretch(1)
        self.map_label = label("请选择地图")
        self.map_label.setWordWrap(False)
        header.addWidget(self.map_label)
        self.map_id_edit = QLineEdit()
        self.map_id_edit.setPlaceholderText("地图 ID")
        self.map_id_edit.setFixedWidth(140)
        self.map_id_edit.setToolTip("输入地图 ID 后回车导入：缺 map.json 时从游戏 Bundle 生成，缺高清图时补渲染，缺怪物模板时自动提取")
        self.map_id_edit.returnPressed.connect(self.import_map_id)
        header.addWidget(self.map_id_edit)
        self.import_btn = self.button(header, "导入地图", self.import_map_id)
        self.button(header, "打开地图", self.open_map)
        self.button(header, "打开 Render", self.open_render)
        outer.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(8)
        left = QVBoxLayout()
        modes = QHBoxLayout()
        modes.setSpacing(8)
        modes.addWidget(label("巡逻模式", "section"))
        self.group = QButtonGroup(self)
        for i, text in enumerate(("单平台", "多平台闭环")):
            b = self.button(modes, text, self.mode_changed)
            b.setCheckable(True)
            self.group.addButton(b, i)
        self.group.button(1).setChecked(True)
        self.helper = label("点击选择整个平台 · 悬停预览范围", "muted")
        self.helper.setWordWrap(False)
        modes.addWidget(self.helper)
        modes.addStretch()
        left.addLayout(modes)
        self.canvas = RenderCanvas()
        self.canvas.picked.connect(self.pick)
        self.canvas.point_picked.connect(self.pick_point)
        left.addWidget(self.canvas, 1)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.button(controls, "−", lambda: self.canvas.zoom(1 / 1.2)).setFixedWidth(50)
        self.button(controls, "+", lambda: self.canvas.zoom(1.2)).setFixedWidth(50)
        self.button(controls, "适应窗口", self.canvas.fit).setFixedWidth(140)
        self.canvas_hint = label("滚轮缩放 · 拖动画布 · 动作连线为示意", "muted")
        controls.addWidget(self.canvas_hint, 1)
        left.addLayout(controls)
        self.demo = RouteDemo()
        self.demo.frame_changed.connect(self.show_demo_frame)
        left.addWidget(self.demo)
        body.addLayout(left, 3)

        inspector = QWidget()
        inspector.setMinimumWidth(340)
        inspector.setMaximumWidth(380)
        right = QVBoxLayout(inspector)
        right.setContentsMargins(12, 0, 0, 0)
        self.inspector_title = label("巡逻路线", "section")
        self.name_label = label("路线名称", "muted")
        right.addWidget(self.inspector_title)
        right.addWidget(self.name_label)
        self.name = QLineEdit(DEFAULT_NAMES["multi"])
        self.name.setMaxLength(64)
        self.name.textChanged.connect(self.invalidate)
        right.addWidget(self.name)

        self.single_panel = QWidget()
        single = QVBoxLayout(self.single_panel)
        single.setContentsMargins(0, 8, 0, 0)
        single.setSpacing(12)
        platform_card = QFrame()
        platform_card.setObjectName("card")
        platform_info = QVBoxLayout(platform_card)
        platform_info.setContentsMargins(16, 16, 16, 16)
        platform_info.setSpacing(8)
        platform_info.addWidget(label("所选平台", "muted"))
        self.single_platform = label("尚未选择", "value")
        self.single_bounds = label("在地图上点击一个平台")
        self.single_sweep = label("整个平台内往返巡逻", "muted")
        self.single_sweep.setMinimumHeight(self.single_sweep.fontMetrics().lineSpacing() * 2)
        platform_info.addWidget(self.single_platform)
        platform_info.addWidget(self.single_bounds)
        platform_info.addWidget(self.single_sweep)
        platform_buttons = QHBoxLayout()
        platform_buttons.setSpacing(8)
        self.locate_single_btn = self.button(platform_buttons, "定位平台", self.locate_single)
        self.clear_single_btn = self.button(platform_buttons, "清除选择", self.clear)
        platform_info.addLayout(platform_buttons)
        single.addWidget(platform_card)
        self.anchor_panel = SingleSettings()
        self.anchor_panel.changed.connect(self.apply_mode_ui)
        self.anchor_panel.changed.connect(self.invalidate)
        single.addWidget(self.anchor_panel)
        self.single_note = label("选择平台后自动预览", "module")
        self.single_note.setToolTip("追怪落点能站的范围：工作范围两端各收「技能单侧 − 10」，含合并的小台阶")
        single.addWidget(self.single_note)
        single.addWidget(label("掉落回归 · 待实测", "muted"))
        self.details_btn = QPushButton("查看巡逻详情")
        self.details_btn.setCheckable(True)
        self.details_btn.toggled.connect(self.toggle_single_details)
        single.addWidget(self.details_btn)
        self.single_actions = QListWidget()
        self.single_actions.setWordWrap(True)
        self.single_actions.setMaximumHeight(200)
        self.single_actions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.single_actions.currentRowChanged.connect(self.preview_action)
        single.addWidget(self.single_actions)
        self.details_btn.hide()
        single.addStretch(1)
        self.single_scroll = QScrollArea()
        self.single_scroll.setWidgetResizable(True)
        self.single_scroll.setWidget(self.single_panel)
        self.single_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget {background:transparent; border:none;}")
        right.addWidget(self.single_scroll, 1)

        # 双平台闭环专属参数面板（追怪补刀 & 跨台吃花）
        self.multi_combat_panel = QFrame()
        self.multi_combat_panel.setObjectName("card")
        mc = QVBoxLayout(self.multi_combat_panel)
        mc.setContentsMargins(12, 10, 12, 10)
        mc.setSpacing(6)
        mc.addWidget(label("双台战斗与吃花", "section"))
        mc_switches = QHBoxLayout()
        mc_switches.setSpacing(12)
        self.multi_chase = QCheckBox("台内补刀追怪")
        self.multi_chase.setChecked(True)
        self.multi_chase.setToolTip("在当前巡逻台面发现残血或射程外怪物时自动走近补刀")
        self.multi_flower = QCheckBox("跨台吃花")
        self.multi_flower.setToolTip("神圣祈祷快到期时提前前往指定平台的吃花位等待，吃完继续双台循环")
        mc_switches.addWidget(self.multi_chase)
        mc_switches.addWidget(self.multi_flower)
        mc_switches.addStretch()
        mc.addLayout(mc_switches)
        self.multi_flower_box = QWidget()
        mfl = QVBoxLayout(self.multi_flower_box)
        mfl.setContentsMargins(0, 2, 0, 0)
        mfl.setSpacing(6)
        lead_row = QHBoxLayout()
        lead_row.setContentsMargins(0, 0, 0, 0)
        lead_lbl = label("吃花提前", "muted")
        lead_lbl.setFixedWidth(62)
        self.multi_flower_lead = QSpinBox()
        self.multi_flower_lead.setRange(5, 60)
        self.multi_flower_lead.setValue(15)
        self.multi_flower_lead.setSuffix(" 秒")
        lead_row.addWidget(lead_lbl)
        lead_row.addWidget(self.multi_flower_lead, 1)
        mfl.addLayout(lead_row)
        self.multi_flower_info = label("点击已选平台上的位置设定吃花位", "muted")
        mfl.addWidget(self.multi_flower_info)
        mc.addWidget(self.multi_flower_box)
        self.multi_flower_box.hide()
        self.multi_combat_panel.hide()
        self.multi_chase.toggled.connect(self.invalidate)
        self.multi_flower.toggled.connect(self._multi_flower_toggled)
        self.multi_flower_lead.valueChanged.connect(self.invalidate)
        right.addWidget(self.multi_combat_panel)

        self.tabs = QTabWidget()
        selection_page = QWidget()
        sl = QVBoxLayout(selection_page)
        self.selection = QListWidget()
        self.selection.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.selection.model().rowsMoved.connect(self.invalidate)
        self.selection.itemDoubleClicked.connect(lambda i: self.canvas.locate(i.data(Qt.ItemDataRole.UserRole)))
        sl.addWidget(label("拖动排序 · 双击定位整个平台", "muted"))
        sl.addWidget(self.selection)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.button(row, "移除", self.remove)
        self.button(row, "清空列表", self.clear)
        sl.addLayout(row)
        self.tabs.addTab(selection_page, "已选平台")
        self.actions = QListWidget()
        self.actions.setWordWrap(True)
        self.actions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.actions.currentRowChanged.connect(self.preview_action)
        self.tabs.addTab(self.actions, "逐段动作")
        right.addWidget(self.tabs, 1)
        self.order_label = label("尚未选择平台", "module")
        right.addWidget(self.order_label)
        self.result = label("可达性：待生成\n末段闭环：待生成\n掉落回归：待实测\n预计每圈：暂无")
        self.result.setStyleSheet("background:#1E1E23; border:1px solid #323238; border-radius:10px; padding:12px;")
        right.addWidget(self.result)
        self.parameters = label("默认物理参数 · 端点留距 20 px\n覆盖留距内的平台范围；不含战斗停留时间", "muted")
        right.addWidget(self.parameters)
        saved = QHBoxLayout()
        saved.setSpacing(8)
        self.saved_routes = QComboBox()
        self.saved_routes.setMinimumContentsLength(4)
        self.saved_routes.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        saved.addWidget(self.saved_routes, 1)
        self.button(saved, "载入", self.load_saved)
        self.delete_saved_btn = self.button(saved, "删除", self.delete_saved)
        self.delete_saved_btn.setToolTip("删除所选保存路线，保留可恢复副本")
        self.delete_saved_btn.setEnabled(False)
        self.saved_routes.currentIndexChanged.connect(
            lambda *_: self.delete_saved_btn.setEnabled(bool(self.bundle and self.saved_routes.currentData())))
        if return_to_main:
            self.button(saved, "返回地图页", self.close)
        right.addLayout(saved)
        body.addWidget(inspector, 1)
        outer.addLayout(body, 1)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.status = label("已选择 0 个平台 · 未保存", "statusText")
        footer.addWidget(self.status, 1)
        self.generate_btn = self.button(footer, "生成路线", self.generate_route)
        self.save_btn = self.button(footer, "保存路线", self.save)
        self.save_btn.setObjectName("primary")
        self.save_btn.setIcon(icon("device-floppy", "#FFFFFF"))
        self.save_btn.setEnabled(False)
        self.start_btn = self.button(footer, "用此路线启动巡逻", self.start_patrol)
        self.start_btn.setIcon(icon("player-play"))
        self.start_btn.setEnabled(False)
        for btn in (self.generate_btn, self.save_btn, self.start_btn):
            btn.setMinimumSize(178, 50)
        outer.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(50)
        self.single_timer = QTimer(self)
        self.single_timer.setSingleShot(True)
        self.single_timer.timeout.connect(self.generate_route)
        self.apply_mode_ui()
        if embedded:
            header.takeAt(2)
            right.removeItem(saved)
            right.insertLayout(1, saved)
            self.setWindowFlags(Qt.WindowType.Widget)
            self.setMinimumSize(0, 0)
            outer.setContentsMargins(0, 0, 0, 0)
            title.hide()
            badge.hide()
            self.start_btn.hide()
            inspector.setMinimumWidth(280)
            inspector.setMaximumWidth(16777215)
            inspector.setMinimumHeight(700)
            self.tabs.setMinimumHeight(250)
            body.removeWidget(inspector)
            inspector_scroll = QScrollArea()
            inspector_scroll.setWidgetResizable(True)
            inspector_scroll.setMinimumWidth(300)
            inspector_scroll.setMaximumWidth(350)
            inspector_scroll.setWidget(inspector)
            body.addWidget(inspector_scroll, 1)
            save_row = QHBoxLayout()
            for b in (self.generate_btn, self.save_btn):
                footer.removeWidget(b)
                b.setMinimumSize(0, 42)
                save_row.addWidget(b)
            right.addLayout(save_row)
        if map_path:
            self.set_map(map_path)

    def button(self, layout, text, fn):
        b = QPushButton(text)
        names = {"导入地图": "download", "打开地图": "map", "打开 Render": "folder-open", "单平台": "square", "多平台闭环": "repeat",
                 "生成路线": "check", "保存路线": "device-floppy", "启动巡逻 · 未接入": "player-play"}
        if text in names:
            b.setIcon(icon(names[text]))
        b.clicked.connect(fn)
        layout.addWidget(b)
        return b

    def mode(self):
        mode = MODES[max(0, self.group.checkedId())]
        return self.anchor_panel.mode() if mode == "single" else mode

    def single_like(self):
        return MODES[max(0, self.group.checkedId())] == "single"

    def ids(self):
        return [self.selection.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.selection.count())]

    def _multi_flower_toggled(self, checked):
        self.multi_flower_box.setVisible(checked)
        ids = self.ids()
        if checked and self._multi_flower is None and self.bundle and ids:
            pid = ids[0]
            p = self.bundle.graph.platforms[pid]
            self._multi_flower = (pid, round((p.x_min + p.x_max) / 2, 1))
        self._sync_multi_flower_ui()
        self.invalidate()

    def _sync_multi_flower_ui(self):
        ids = self.ids()
        two_plat = not self.single_like() and len(ids) == 2
        self.multi_combat_panel.setVisible(two_plat)
        if self._multi_flower and self._multi_flower[0] not in ids:
            self._multi_flower = None
        if two_plat and self.multi_flower.isChecked():
            if self._multi_flower is None and self.bundle and ids:
                pid = ids[0]
                p = self.bundle.graph.platforms[pid]
                self._multi_flower = (pid, round((p.x_min + p.x_max) / 2, 1))
            if self._multi_flower:
                self.multi_flower_info.setText(f"吃花位：P{self._multi_flower[0]} · X {self._multi_flower[1]:g}（点击平台可改）")
            else:
                self.multi_flower_info.setText("点击已选平台上的位置设定吃花位")
            self.canvas.multi_flower = self._multi_flower
        else:
            self.canvas.multi_flower = None
        self.multi_flower_box.setVisible(two_plat and self.multi_flower.isChecked())

    def set_map(self, path):
        try:
            before = self.source_stamp(path)
            bundle = load_bundle(path, self.startup_config)
            if before != self.source_stamp(path):
                raise ValueError("地图或物理参数在加载时变化，请重新打开")
            try:
                image = load_scene(path)
            except (ValueError, OSError, KeyError, TypeError):
                image = None
            self.bundle = bundle
            self._map_stamp = before
            self.render_source = None
            self._loaded_identity = self._loaded_revision = None
            self._multi_flower = None
            self.canvas.bundle, self.canvas.image = bundle, image
            self.map_label.setText(f"地图 {bundle.graph.map_id}")
            self.clear()
            self.refresh_saved()
            self.canvas.fit()
            if image is None:
                self.status.setText("已加载拓扑 · 高清图片缺失，可打开 Render")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.status.setText(f"地图加载失败：{exc}")

    @staticmethod
    def source_stamp(path):
        files = (Path(path), Path(__file__).resolve().parents[3] / "config/default.yaml")
        return tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in files)

    def file_dialog_parent(self):
        proxy = self.window().graphicsProxyWidget()
        if proxy is not None and proxy.scene() is not None:
            views = proxy.scene().views()
            if views:
                return views[0].window()
        return self

    def open_map(self):
        path, _ = QFileDialog.getOpenFileName(self.file_dialog_parent(), "打开地图 map.json", "", "地图 (map.json)")
        if path:
            self.set_map(path)

    def import_map_id(self):
        if self.import_future:
            return
        map_id = self.map_id_edit.text().strip()
        if not map_id.isdigit() or len(map_id) > 9:
            self.status.setText("地图 ID 必须是最多 9 位数字")
            return
        from src.mapimport.importer import ensure_map_isolated
        self.import_future = self.import_pool.submit(ensure_map_isolated, map_id, maps_root=self.root_dir / "data" / "maps")
        self.import_btn.setEnabled(False)
        self.map_id_edit.setEnabled(False)
        self.status.setText(f"正在导入地图 {map_id.zfill(9)}（低资源模式，请耐心等待）…")

    IMPORT_RESULTS = {
        "complete": "地图已有高清图，直接打开",
        "scene_added": "已补渲染高清图",
        "imported": "已从游戏 Bundle 生成地图与高清图；角色进入该图后控制台自动识别切换",
        "imported_no_scene": "已生成地图，但高清图渲染失败（仅显示拓扑）",
        "no_scene": "高清图渲染失败，仅显示拓扑",
    }

    def poll_import(self):
        if not self.import_future or not self.import_future.done():
            return
        future, self.import_future = self.import_future, None
        self.import_btn.setEnabled(True)
        self.map_id_edit.setEnabled(True)
        try:
            path, done, mobs = future.result()
        except Exception as exc:
            self.status.setText(f"导入失败：{exc}")
            return
        self.set_map(path)
        if self.bundle and Path(self.bundle.path).resolve() == Path(path).resolve():
            self.status.setText(f"地图 {self.bundle.graph.map_id} · {self.IMPORT_RESULTS.get(done, done)}"
                                + self.mob_summary(mobs))

    @staticmethod
    def mob_summary(mobs):
        parts = []
        if mobs.get("added"):
            parts.append(f"已提取怪物模板 {len(mobs['added'])} 个（控制台切到该图时生效）")
        if mobs.get("failed"):
            parts.append("怪物模板提取失败：" + "、".join(mobs["failed"]))
        return "".join(" · " + part for part in parts)

    def open_render(self):
        path, _ = QFileDialog.getOpenFileName(self.file_dialog_parent(), "打开对应地图的 Render 报告", "", "JSON (*.json)")
        if path:
            try:
                self.set_render(path)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.status.setText(f"Render 加载失败：{exc}")

    def set_render(self, path):
        if not self.bundle:
            raise ValueError("请先加载地图拓扑")
        image = load_scene(path)
        import json
        doc = json.loads(self.bundle.path.read_text(encoding="utf-8"))
        bounds = doc.get("scene", {}).get("world_bounds")
        pix, origin = image
        if bounds != [origin[0], origin[1], origin[0] + pix.width(), origin[1] + pix.height()]:
            raise ValueError("Render 世界边界与当前地图不匹配")
        self.canvas.image = image
        self.render_source = str(Path(path).resolve())
        self.canvas.redraw()
        self.canvas.fit()

    def pick(self, pid):
        if not self.bundle or pid not in self.bundle.graph.platforms or pid in self.ids():
            return
        if self.single_like():
            self.selection.clear()
            self.anchor_panel.reset_point()
        else:
            self._just_picked_pid = pid
        if self.selection.count() >= 32:
            self.status.setText("最多选择 32 个平台")
            return
        p = self.bundle.graph.platforms[pid]
        item = QListWidgetItem(f"P{pid}\nX: {p.x_min:g} → {p.x_max:g}\n水平跨度: {p.x_max - p.x_min:g} px")
        item.setData(Qt.ItemDataRole.UserRole, pid)
        self.selection.addItem(item)
        self.invalidate()

    def pick_point(self, pid, x):
        """点击已选平台上的位置设站点或吃花位。"""
        if self.single_like():
            if pid not in self.ids():
                return
            lo, hi = self.work_range(pid)
            self.anchor_panel.set_point(min(max(x, lo), hi))
            return
        if self._just_picked_pid == pid:
            self._just_picked_pid = None
            return
        self._just_picked_pid = None
        ids = self.ids()
        if len(ids) == 2 and self.multi_flower.isChecked() and pid in ids and self.bundle:
            p = self.bundle.graph.platforms[pid]
            margin = min(10.0, max(0.0, (p.x_max - p.x_min) / 4.0))
            fx = round(min(max(x, p.x_min + margin), p.x_max - margin), 1)
            self._multi_flower = (pid, fx)
            self.invalidate()

    def _spawns(self, pid):
        guard = getattr(self.bundle, "guard", None)
        return guard.spawn_xs.get(pid, []) if guard else []

    def auto_range(self, pid):
        from src.combat.patrol.platform_plan import working_range
        cfg = self.bundle.cfg or __import__("src.common.config", fromlist=["load_config"]).load_config()
        lo, hi, _ = working_range(self.bundle.graph.platforms[pid], None, self._spawns(pid), cfg)
        return lo, hi

    def work_range(self, pid):
        return tuple(self.anchor_panel.x_range or self.auto_range(pid))

    def spawn_center(self, pid):
        from src.combat.patrol.platform_plan import anchor_settings, merged_steps, station_center
        work = self.work_range(pid)
        cfg = self.bundle.cfg or __import__("src.common.config", fromlist=["load_config"]).load_config()
        guard = getattr(self.bundle, "guard", None)
        steps = (merged_steps(self.bundle.graph, pid, cfg, work)
                 if self.anchor_panel.merge_steps_enabled else ())
        opts = anchor_settings(cfg)
        highest_only = bool(opts.get("station_highest_level_only", True))
        levels = guard.spawn_levels if guard and hasattr(guard, "spawn_levels") else None
        return station_center(work, self._spawns(pid), steps, guard.spawn_xs if guard else None,
                              platform_id=pid, spawn_levels=levels, highest_level_only=highest_only)

    def mode_changed(self):
        if self.single_like():
            while self.selection.count() > 1:
                self.selection.takeItem(self.selection.count() - 1)
        if self.name.text().strip() in ("", *DEFAULT_NAMES.values()):
            self.name.setText(DEFAULT_NAMES["single" if self.single_like() else "multi"])
        self.apply_mode_ui()
        self.invalidate()

    def apply_mode_ui(self):
        single = self.single_like()
        self.anchor_panel.setVisible(single)
        self.single_scroll.setVisible(single)
        self.single_panel.setVisible(single)
        for widget in (self.tabs, self.order_label, self.result, self.parameters, self.generate_btn):
            widget.setVisible(not single)
        self._sync_multi_flower_ui()
        self.inspector_title.setText("巡逻平台" if single else "巡逻路线")
        self.name_label.setText("预设名称" if single else "路线名称")
        self.save_btn.setText("保存并返回" if self.return_to_main else ("保存平台" if single else "保存路线"))
        self.helper.setText("点击切换平台 · 再点平台上的位置设站点 / 吃花位" if single else
                            "点击选择整个平台（选 2 个平台可开启跨台吃花与补刀）")
        self.selection.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if single else QAbstractItemView.DragDropMode.InternalMove)
        self.canvas.single_mode = single
        self.canvas_hint.setText("玫红：站点 · 绿色：吃花位 · 蓝色：追怪范围\n滚轮缩放 · 拖动画布" if single
                                 else "滚轮缩放 · 拖动画布 · 橙色连线为闭环动作示意")

    def locate_single(self):
        if self.ids():
            self.canvas.locate(self.ids()[0])

    def toggle_single_details(self, expanded):
        self.single_actions.setVisible(expanded)
        self.details_btn.setText("收起巡逻详情" if expanded else "查看巡逻详情")
        if expanded:
            QTimer.singleShot(0, self.scroll_single_details)

    def scroll_single_details(self):
        if self.details_btn.isChecked():
            self.single_scroll.ensureWidgetVisible(self.single_actions, 0, 12)

    def schedule_single_preview(self):
        if self.single_like() and self.bundle and len(self.ids()) == 1:
            self.single_timer.start(120)

    def clear(self):
        self.selection.clear()
        self._multi_flower = None
        self.invalidate()

    def remove(self):
        if self.selection.currentRow() >= 0:
            self.selection.takeItem(self.selection.currentRow())
            self.invalidate()

    def _multi_route_fields(self):
        """Return (chase, flower_dict_or_None) for 2-platform multi routes."""
        ids = self.ids()
        if self.single_like() or len(ids) != 2:
            return None, None
        chase = bool(self.multi_chase.isChecked())
        flower = None
        if self.multi_flower.isChecked():
            if self._multi_flower is None:
                return chase, {"enabled": True, "lead_s": self.multi_flower_lead.value()}
            fpid, fx = self._multi_flower
            flower = {"enabled": True, "platform_id": int(fpid), "x": float(fx), "lead_s": self.multi_flower_lead.value()}
        return chase, flower

    def invalidate(self, *_):
        self.demo.set_plan(None)
        self.revision += 1
        self.plan = None
        self.canvas.plan = None
        self.canvas.anchor = None
        self.canvas.active = None
        self.canvas.selected = self.ids()
        self._sync_multi_flower_ui()
        self.canvas.redraw()
        self.actions.clear()
        self.single_actions.clear()
        self.details_btn.setChecked(False)
        self.single_actions.hide()
        self.details_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        ids = self.ids()
        if self.bundle:
            for index, pid in enumerate(ids):
                p = self.bundle.graph.platforms[pid]
                self.selection.item(index).setText(f"{index + 1} · P{pid}\nX: {p.x_min:g} → {p.x_max:g}\n水平跨度: {p.x_max - p.x_min:g} px")
        self.order_label.setText(" → ".join(f"P{i}" for i in [*ids, *ids[:1]]) if ids else "尚未选择平台")
        self.result.setText("可达性：待生成\n末段闭环：待生成\n掉落回归：待实测\n预计每圈：暂无")
        self.anchor_panel.show_plan(None)
        if self.single_like():
            if ids and self.bundle:
                self.anchor_panel.set_auto_range(self.auto_range(ids[0]))
                self.anchor_panel.set_center(self.spawn_center(ids[0]))
            else:
                self.anchor_panel.set_auto_range(None)
                self.anchor_panel.set_center(None)
            self.locate_single_btn.setEnabled(bool(ids))
            self.clear_single_btn.setEnabled(bool(ids))
            self.single_platform.setText(f"P{ids[0]}" if ids else "尚未选择")
            if ids and self.bundle:
                p = self.bundle.graph.platforms[ids[0]]
                inset = min(20, (p.x_max - p.x_min) / 4)
                self.single_bounds.setText(f"X: {p.x_min:g} → {p.x_max:g}\n水平跨度: {p.x_max - p.x_min:g} px")
                self.single_sweep.setText(f"往返范围: {p.x_min + inset:g} → {p.x_max - inset:g}\n左右端各留 {inset:g} px")
            else:
                self.single_bounds.setText("在地图上点击一个平台")
                self.single_sweep.setText("平台内往返巡逻")
            self.single_note.setText("正在预览单平台…" if ids else "选择平台后自动预览")
            self.status.setText(f"P{ids[0]} · 未保存" if ids else "请选择一个巡逻平台")
        else:
            self.status.setText(f"已选择 {len(ids)} 个平台 · 未保存")
        self.single_timer.stop()
        self.schedule_single_preview()

    def generate_route(self):
        if not self.bundle or self.future:
            return
        self.single_timer.stop()
        try:
            if self._map_stamp is not None and self._map_stamp != self.source_stamp(self.bundle.path):
                raise ValueError("地图或物理参数已变化，请重新打开地图并校验")
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        ids, mode = self.ids(), self.mode()
        self.job_revision = self.revision
        anchor = flower = None
        chase = True
        if self.single_like():
            mode, anchor, chase, flower = self.anchor_panel.route_fields()
        elif len(ids) == 2:
            m_chase, m_flower = self._multi_route_fields()
            chase = True if m_chase is None else m_chase
            flower = m_flower
        x_range = self.anchor_panel.x_range if self.single_like() else None
        merge_steps = self.anchor_panel.merge_steps_enabled if self.single_like() else True
        self.future = self.pool.submit(
            generate, self.bundle.graph, ids, self.bundle.walk_speed, mode,
            cfg=self.bundle.cfg, guard=self.bundle.guard, anchor=anchor,
            flower=flower, chase=chase, x_range=x_range, merge_steps=merge_steps)
        self.generate_btn.setEnabled(False)
        self.status.setText("正在预览平台内巡逻…" if self.single_like() else "正在生成路线…")

    def poll(self):
        self.poll_import()
        if self.plan and time.monotonic() - self._demo_source_check >= 1:
            self._demo_source_check = time.monotonic()
            try:
                if self._map_stamp != self.source_stamp(self.bundle.path):
                    raise ValueError("地图或物理参数已变化，请重新打开地图并校验")
            except (OSError, ValueError) as exc:
                self.invalidate()
                self.status.setText(str(exc))
        if not self.future or not self.future.done():
            return
        future, self.future = self.future, None
        self.generate_btn.setEnabled(True)
        if self.job_revision != self.revision:
            self.schedule_single_preview()
            return
        try:
            self.accept_plan(future.result())
        except (ValueError, KeyError, TypeError) as exc:
            self.status.setText(str(exc))
            if self.single_like():
                self.single_note.setText(f"预览失败：{exc}")

    def accept_plan(self, plan):
        self.single_timer.stop()
        self.plan = plan
        self.canvas.plan = plan
        single = self.single_like() and plan.anchor
        self.canvas.anchor = plan.anchor if single else None
        if self.single_like():
            self.anchor_panel.show_plan(plan.anchor, plan.error)
        self.demo.set_plan(None if self.single_like() else plan)
        self.canvas.redraw()
        self.actions.clear()
        for i, action in enumerate(plan.actions):
            self.actions.addItem(
                f"{i + 1:02d}  {ACTION_NAMES[action.kind]}  · {action.seconds:.2f}s\n"
                f"P{action.source} → P{action.target}  x {action.points[0][0]:.1f} → {action.points[-1][0]:.1f}"
                + (" · 闭环末段" if action.closure else ""))
        self.single_actions.clear()
        valid = plan.closed and not plan.error
        self.save_btn.setEnabled(valid)
        self._saved_name = None
        self.start_btn.setEnabled(False)
        self.result.setText(
            f"可达性：{'拓扑通过' if valid else '未通过'}\n"
            f"末段闭环：{'通过' if plan.closed else '未通过'}\n"
            f"掉落回归：待实测\n预计每圈：{plan.seconds:.1f} 秒"
            + ("（部分路线）" if not valid else "") + guard_lines(plan))
        if self.single_like():
            ends = (plan.anchor or {}).get("endpoints") or ()
            note = f"追怪范围 {ends[0]:g} ↔ {ends[-1]:g}（{ends[-1] - ends[0]:g} px）" if ends else "预览就绪"
            self.single_note.setText(note if valid else f"预览未通过：{plan.error}")
            self.details_btn.setEnabled(valid)
            self.status.setText(plan.error or f"P{plan.platforms[0]} · 预览就绪 · 未保存")
        else:
            self.status.setText(plan.error or f"已生成 {len(plan.actions)} 段动作 · 未保存")

    def show_demo_frame(self, frame):
        self.canvas.set_demo_frame(frame)
        if frame:
            for actions in (self.actions, self.single_actions):
                if actions.currentRow() != frame.index:
                    actions.blockSignals(True)
                    actions.setCurrentRow(frame.index)
                    actions.blockSignals(False)

    def preview_action(self, index):
        if self.demo.timeline and 0 <= index < len(self.demo.timeline.actions):
            self.demo.seek(self.demo.timeline.ends[index - 1] if index else 0.)
        self.canvas.active = index if index >= 0 else None
        self.canvas.redraw()
        if self.plan and 0 <= index < len(self.plan.actions):
            a = self.plan.actions[index]
            xs, ys = zip(*a.points)
            self.canvas.fitInView(
                QRectF(min(xs) - 120, min(ys) - 160, max(xs) - min(xs) + 240, max(ys) - min(ys) + 320),
                Qt.AspectRatioMode.KeepAspectRatio)
            self.canvas.redraw()

    def start_patrol(self):
        if self.embedded:
            self.status.setText("请在总览选择已保存路线并启动巡逻")
            return
        name = getattr(self, "_saved_name", None)
        if not name:
            self.status.setText("请先保存路线，再启动巡逻")
            return
        from src.ui.bridge_client import BridgeError, start_patrol
        try:
            result = start_patrol(self.root_dir, name)
        except BridgeError as exc:
            self.status.setText(f"启动失败：{exc}")
            return
        if not result.get("running"):
            self.status.setText(f"启动未生效：{result.get('stop_reason') or result}")
            return
        self.status.setText(f"已在控制台按「{name}」启动巡逻（{self.mode()}）")

    def save(self):
        if not self.plan or not self.plan.closed or self.plan.error:
            return
        try:
            if self._map_stamp is not None and self._map_stamp != self.source_stamp(self.bundle.path):
                self.invalidate()
                raise ValueError("地图或物理参数已变化，请重新打开地图并校验")
            route = {
                "version": 1,
                "map_id": self.bundle.graph.map_id,
                "name": self.name.text(),
                "patrol_mode": self.mode(),
                "topology_signature": self.bundle.signature,
                "platforms": [
                    {"platform_id": pid, "pick": [(p.x_min + p.x_max) / 2, p.surface_y_at((p.x_min + p.x_max) / 2)],
                     "x_range": self.anchor_panel.x_range if self.single_like() else None}
                    for pid in self.ids() for p in [self.bundle.graph.platforms[pid]]
                ],
                "editor_source": {"version": 1, "map_path": str(self.bundle.path), "render_path": self.render_source},
                "preview": {
                    "version": 1, "offline": True, "physics_source": "config/default.yaml",
                    "walk_speed": self.bundle.walk_speed, "endpoint_margin": 20, "closed": True,
                    "seconds": self.plan.seconds, "actions": [asdict(a) for a in self.plan.actions],
                },
            }
            if self.single_like():
                mode, anchor, chase, flower = self.anchor_panel.route_fields()
                if self.anchor_panel.needs_point and self.anchor_panel.point_x is None:
                    raise ValueError("请先选择平台并设定吃花位")
                route["patrol_mode"] = mode
                if anchor is not None:
                    route["anchor"] = anchor
                route["chase_on_platform"] = chase
                if not self.anchor_panel.merge_steps_enabled:
                    route["merge_steps"] = False
                if flower is not None:
                    route["flower"] = flower
            elif len(self.ids()) == 2:
                m_chase, m_flower = self._multi_route_fields()
                if m_chase is False:
                    route["chase_on_platform"] = False
                elif m_flower is not None:
                    route["chase_on_platform"] = True
                if m_flower is not None:
                    if m_flower.get("platform_id") is None or m_flower.get("x") is None:
                        raise ValueError("请在已选的两个平台之一上点击设定跨台吃花位")
                    route["flower"] = m_flower
            import json
            if len(json.dumps(route, ensure_ascii=False, indent=2).encode("utf-8")) > 2**20:
                raise ValueError("草稿超过 1 MiB，请减少平台数量")
            identity = (route["map_id"], route["name"])
            expected = self._loaded_revision if identity == self._loaded_identity else None
            self.store.save(route, expected_revision=expected, protect_existing=True)
            self._loaded_identity = identity
            self._loaded_revision = self.store.revision(route)
            self._saved_name = route["name"]
            self.start_btn.setEnabled(True)
            self.refresh_saved(route["name"])
            self.status.setText("路线已保存到 M7 草稿目录" if not self.store.formal else "路线已保存到正式巡逻目录")
            self.route_saved.emit(route, self.bundle, self.plan)
        except (ValueError, OSError) as exc:
            self.status.setText(f"保存失败：{exc}")

    def load_saved(self):
        if not self.bundle:
            return
        try:
            name = self.saved_routes.currentData() or self.name.text()
            route = self.store.load(self.bundle.graph.map_id, name)
            self.restore_route(route)
        except (ValueError, OSError) as exc:
            self.status.setText(f"读取失败：{exc}")

    def refresh_saved(self, selected=None):
        from src.ui.render.library import is_hd
        selected = selected or self.saved_routes.currentData()
        self._saved_revisions = {}
        self.saved_routes.clear()
        self.saved_routes.addItem("已保存路线", None)
        if self.bundle:
            for route in self.store.list(self.bundle.graph.map_id):
                if is_hd(route):
                    self.saved_routes.addItem(route["name"], route["name"])
                    self._saved_revisions[route["name"]] = self.store.revision(route)
        self.saved_routes.setCurrentIndex(max(0, self.saved_routes.findData(selected)))

    def delete_saved(self):
        if not self.isEnabled() or not self.bundle or not self.saved_routes.currentData():
            return
        name = self.saved_routes.currentData()
        identity = (self.bundle.graph.map_id, name)
        try:
            backup = self.store.delete(*identity, expected=self._saved_revisions[name])
            if self._loaded_identity == identity:
                self._loaded_identity = self._loaded_revision = None
                self._saved_name = None
                self.start_btn.setEnabled(False)
            self.refresh_saved()
            self.status.setText(f"已删除路线：{name} · 已保留可恢复副本")
            self.status.setToolTip(str(backup))
            self.route_deleted.emit(identity)
        except (ValueError, OSError, KeyError) as exc:
            self.status.setText(f"删除失败：{exc}")
            self.refresh_saved(name)

    def restore_route(self, route):
        check(route)
        if not self.bundle or route["map_id"] != self.bundle.graph.map_id:
            raise ValueError("路线地图不匹配")
        self._loaded_identity = (route["map_id"], route["name"])
        self._loaded_revision = self.store.revision(route)
        self.name.setText(route["name"])
        from src.ui.render.library import remap_route
        route, remapped = remap_route(route, self.bundle)
        if len(route["platforms"]) > 32 or any(p["platform_id"] not in self.bundle.graph.platforms for p in route["platforms"]):
            raise ValueError("草稿平台不存在或数量超出限制")
        self.group.button(1 if route["patrol_mode"] == "multi" else 0).setChecked(True)
        self.apply_mode_ui()
        self.name.setText(route["name"])
        self.clear()
        for point in route["platforms"]:
            self.pick(point["platform_id"])
        self._just_picked_pid = None
        if route["patrol_mode"] != "multi":
            self.anchor_panel.set_route(route["patrol_mode"], route.get("anchor"), route.get("chase_on_platform"),
                                        route.get("flower"), route["platforms"][0].get("x_range"),
                                        route.get("merge_steps"))
        else:
            fl = route.get("flower") or {}
            self.multi_chase.blockSignals(True)
            self.multi_flower.blockSignals(True)
            self.multi_flower_lead.blockSignals(True)
            self.multi_chase.setChecked(route.get("chase_on_platform") is not False)
            self.multi_flower.setChecked(bool(fl.get("enabled")))
            self.multi_flower_lead.setValue(int(round(fl.get("lead_s") or 15)))
            self._multi_flower = (int(fl["platform_id"]), float(fl["x"])) if fl.get("enabled") and fl.get("platform_id") is not None and fl.get("x") is not None else None
            self.multi_chase.blockSignals(False)
            self.multi_flower.blockSignals(False)
            self.multi_flower_lead.blockSignals(False)
        self.apply_mode_ui()
        self.invalidate()
        source = route.get("editor_source") or {}
        if isinstance(source, dict) and source.get("render_path"):
            try:
                self.set_render(source["render_path"])
            except (ValueError, OSError, KeyError, TypeError):
                self.render_source = None
        self.generate_route()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.canvas.fit)

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.timer.stop()
            self.single_timer.stop()
            self.demo.pause()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.import_pool.shutdown(wait=False, cancel_futures=True)
            self.closed.emit()
        super().closeEvent(event)
