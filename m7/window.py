from PySide6.QtWidgets import QLabel, QMainWindow, QTabWidget


class M7Window(QMainWindow):
    def __init__(self, backend, paths):
        super().__init__()
        self.backend, self.paths = backend, paths
        self.setWindowTitle("MapleTool M7 · 独立预览 · 模拟数据 · 未连接游戏")
        self.resize(1280, 800)
        self.tabs = QTabWidget()
        for title in ("总览", "感知画面", "地图路线", "配置", "诊断"):
            self.tabs.addTab(QLabel("独立预览 · 模拟数据 · 未连接游戏"), title)
        self.setCentralWidget(self.tabs)

