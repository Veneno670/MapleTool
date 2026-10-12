"""统一视觉样式与轻量组件。"""
from PySide6.QtWidgets import QLabel, QFrame, QVBoxLayout

STYLE = """
QWidget { color: #dfe8f1; font-family: "Microsoft YaHei UI"; font-size: 13px; }
QMainWindow, QStackedWidget { background: #101923; }
QFrame#card { background: #192532; border: 1px solid #2b3c4d; border-radius: 12px; }
QLabel#muted { color: #93a8ba; }
QLabel#title { font-size: 25px; font-weight: 700; color: #f2f6fa; }
QLabel#value { font-size: 28px; font-weight: 700; color: #78dec5; }
QLabel#badge { color: #8ce5ce; background: #1b3a36; border-radius: 8px; padding: 8px 12px; }
QPushButton { background: #253747; border: 1px solid #3d5366; border-radius: 7px; padding: 8px 16px; }
QPushButton:hover { background: #344e61; }
QPushButton:disabled { color: #6c7e8f; background: #1b2936; border-color: #2b3c4d; }
QPushButton#primary { background: #54c9ac; color: #10251f; border: none; font-weight: 700; }
QPushButton#danger { background: #59303d; color: #ffbfca; border: 1px solid #a65364; font-weight: 700; }
QComboBox, QSpinBox, QLineEdit { background: #111e2a; border: 1px solid #3b5064; border-radius: 6px; padding: 7px; min-height: 22px; }
QComboBox QAbstractItemView { background: #1b2b3b; color: #dfe8f1; selection-background-color: #325c66; }
QListWidget { background: #13202c; border: none; border-radius: 10px; outline: none; }
QListWidget::item { padding: 14px 12px; margin: 3px 5px; border-radius: 7px; }
QListWidget::item:selected { background: #264a49; color: #9debd7; }
QPlainTextEdit, QTextEdit, QTableWidget { background: #101c28; border: 1px solid #2d4355; border-radius: 7px; padding: 7px; }
QHeaderView::section { background: #243646; padding: 8px; border: none; }
QCheckBox { spacing: 8px; }
QScrollArea { border: none; background: transparent; }
QToolTip { background: #26394b; color: #eef6ff; border: 1px solid #486276; }
"""


def label(text, kind=None):
    item = QLabel(text)
    if kind:
        item.setObjectName(kind)
    item.setWordWrap(True)
    return item


def card(title, text=""):
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(20, 16, 20, 16)
    layout.addWidget(label(title, "muted"))
    value = label(text, "value")
    layout.addWidget(value)
    return box, value

