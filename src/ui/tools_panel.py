"""离线工具入口与显式日志读取；不启动生产脚本。"""
from pathlib import Path
import uuid
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QPushButton,QGroupBox,QFileDialog,QPlainTextEdit,QComboBox,QScrollArea
from src.ui.theme import label


def tool_catalog():
    return [
        {"title":"地图导入","command":"scripts/import_map.py <map_id>","status":"未接入"},
        {"title":"高清地图 Render","command":"tools/启动地图Render.cmd","status":"未接入"},
        {"title":"重建拓扑","command":"scripts/build_topology.py","status":"未接入"},
        {"title":"生产巡逻编辑器","command":"tools/patrol_editor.py","status":"开发中"},
        {"title":"战斗审计","command":"scripts/combat_audit.py","status":"未接入"},
        {"title":"导航回归","command":"scripts/nav_regression.py","status":"未接入"}]


def read_log(path):
    path=Path(path)
    if path.suffix.lower() not in (".json",".jsonl",".log",".txt") or path.stat().st_size>2**20:
        raise ValueError("仅支持最多 1MiB 的文本日志")
    return path.read_text(encoding="utf-8",errors="replace")


class ToolsPanel(QWidget):
    def __init__(self, paths):
        super().__init__(); self.paths=paths
        layout=QVBoxLayout(self)
        layout.addWidget(label("工具与离线记录","title"))
        layout.addWidget(label("生产工具入口已预留；当前不会启动脚本或连接游戏。","muted"))
        scroll=QScrollArea(); scroll.setWidgetResizable(True)
        content=QWidget(); body=QVBoxLayout(content)
        self.tool_buttons=[]
        for tool in tool_catalog():
            row=QHBoxLayout(); row.setSpacing(8); b=QPushButton(tool["title"]+" · "+tool["status"]); b.setEnabled(False)
            b.setToolTip(tool["command"]); self.tool_buttons.append(b)
            row.addWidget(b); row.addWidget(label(tool["command"],"muted"),1); body.addLayout(row)
        self.advanced=QGroupBox("高级调试（未接入）"); self.advanced.setCheckable(True)
        inner=QVBoxLayout(self.advanced)
        for title in ("平台内走位", "动作序列", "动作与录制实验"):
            b=QPushButton(title+" · 未接入"); b.setEnabled(False); inner.addWidget(b); self.tool_buttons.append(b)
        inner.addWidget(label("逻辑键：left / right / up / down / jump / attack；真实动作需允许控制、前台和控制锁。","muted"))
        self.advanced.setChecked(False)
        # A checkable group alone disables children but does not collapse them.
        self.advanced.toggled.connect(lambda checked: [inner.itemAt(i).widget().setVisible(checked) for i in range(inner.count())])
        for i in range(inner.count()): inner.itemAt(i).widget().hide()
        body.addWidget(self.advanced)
        row=QHBoxLayout(); row.setSpacing(8); self.sessions=QComboBox(); row.addWidget(self.sessions,1)
        refresh=QPushButton("刷新 M7 记录"); refresh.clicked.connect(self.refresh); row.addWidget(refresh)
        open_saved=QPushButton("查看所选"); open_saved.clicked.connect(self.open_saved); row.addWidget(open_saved)
        body.addLayout(row)
        row=QHBoxLayout(); row.setSpacing(8); choose=QPushButton("选择离线日志…"); choose.clicked.connect(self.choose); row.addWidget(choose)
        export=QPushButton("导出当前日志到 M7"); export.clicked.connect(self.export); row.addWidget(export); body.addLayout(row)
        self.log=QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMinimumHeight(110); self.log.setMaximumBlockCount(10000); body.addWidget(self.log)
        self.message=label("未读取生产日志；只打开你选择的文本文件。","muted"); body.addWidget(self.message)
        scroll.setWidget(content); layout.addWidget(scroll,1); self.refresh()

    def refresh(self):
        self.sessions.clear()
        root=self.paths.root
        # Bounded listing of M7-owned event exports only; never follows arbitrary payload paths.
        files=list(self.paths.logs_dir.glob("*.json"))[:100] if self.paths.logs_dir.exists() else []
        for path in sorted(files,reverse=True): self.sessions.addItem(path.name,str(path))

    def open_path(self,path):
        try:
            self.log.setPlainText(read_log(path)); self.message.setText("只读日志："+Path(path).name)
        except (OSError,ValueError) as exc: self.message.setText(str(exc))

    def open_saved(self):
        if self.sessions.currentData(): self.open_path(self.sessions.currentData())

    def choose(self):
        path,_=QFileDialog.getOpenFileName(self,"选择离线日志","","文本日志 (*.json *.jsonl *.log *.txt)")
        if path: self.open_path(path)

    def export(self):
        text=self.log.toPlainText()
        if not text: return
        try:
            root=self.paths.logs_dir; root.mkdir(parents=True,exist_ok=True)
            path=self.paths.checked(root/(uuid.uuid4().hex+".txt"))
            with path.open("x",encoding="utf-8") as stream: stream.write(text)
            self.message.setText("已导出："+path.name)
        except OSError as exc: self.message.setText("导出失败："+str(exc))
