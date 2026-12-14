"""Apple macOS Human Interface Guidelines (Dark Mode) 统一视觉样式与轻量排版组件。"""
from html import escape

from PySide6.QtWidgets import QLabel, QFrame, QVBoxLayout
from PySide6.QtCore import Qt

UI_FONT_FAMILIES = (
    "SF Pro Display",
    "SF Pro Text",
    "PingFang SC",
    "Segoe UI Variable Text",
    "Segoe UI",
    "Microsoft YaHei UI",
)

STYLE = """
QWidget {
    color: #F5F5F7;
    font-family: "SF Pro Text", "PingFang SC", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI";
    font-size: 14px;
    font-weight: 400;
}
QMainWindow, QStackedWidget, QDialog { background: #161618; }
QFrame#card { background: #222226; border: 1px solid #323237; border-radius: 12px; }
QLabel#muted { color: #98989D; font-size: 12px; font-weight: 400; }
QLabel#title { font-size: 20px; font-weight: 600; color: #F5F5F7; }
QLabel#value { font-size: 20px; font-weight: 600; color: #F5F5F7; }
QLabel#badge {
    font-size: 12px; font-weight: 500; color: #64D2FF;
    background: #16293D; border: 1px solid #244568; border-radius: 10px; padding: 4px 10px;
}
QPushButton {
    font-size: 13px; font-weight: 500; color: #F5F5F7;
    background: #2C2C31; border: 1px solid #3D3D44; border-radius: 8px; padding: 7px 14px;
}
QPushButton:hover { background: #36363C; border-color: #4E4E57; }
QPushButton:pressed { background: #404048; }
QPushButton:disabled { color: #636366; background: #202024; border-color: #2C2C30; }
QPushButton#primary {
    background: #0A84FF; color: #FFFFFF; border: 1px solid #2E95FF; font-weight: 600;
}
QPushButton#primary:hover { background: #2492FF; border-color: #52A8FF; }
QPushButton#primary:pressed { background: #0071E3; }
QPushButton#danger {
    background: #3A1D20; color: #FF6961; border: 1px solid #7A2E34; font-weight: 600;
}
QPushButton#danger:hover { background: #4C2327; border-color: #FF453A; }
QPushButton#primary:disabled, QPushButton#danger:disabled {
    color: #636366; background: #202024; border: 1px solid #2C2C30;
}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: #1C1C20; color: #F5F5F7;
    border: 1px solid #38383E; border-radius: 8px; padding: 6px 10px; min-height: 22px;
    selection-background-color: #0A84FF; selection-color: #FFFFFF;
}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover { border-color: #4A4A52; }
QComboBox QAbstractItemView {
    background: #242429; color: #F5F5F7; border: 1px solid #3A3A40; border-radius: 8px;
    selection-background-color: #0A84FF; selection-color: #FFFFFF; outline: none; padding: 4px;
}
QListWidget { background: #1C1C20; border: 1px solid #2F2F35; border-radius: 10px; outline: none; }
QListWidget::item { padding: 12px; margin: 3px 5px; border-radius: 8px; }
QListWidget::item:hover { background: #28282E; }
QListWidget::item:selected { background: #1D3557; color: #FFFFFF; }
QPlainTextEdit, QTextEdit, QTableWidget {
    background: #1B1B1F; border: 1px solid #2F2F35; border-radius: 10px; padding: 6px;
}
QHeaderView::section {
    background: #232328; color: #98989D; padding: 7px 8px; border: none;
    border-bottom: 1px solid #323238; font-weight: 600;
}
QCheckBox { spacing: 8px; color: #EBEBF0; }
QScrollArea { border: none; background: #161618; }
QScrollArea > QWidget > QWidget { background: #161618; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 1px; }
QScrollBar::handle:vertical { background: #48484F; min-height: 28px; border-radius: 3px; }
QScrollBar::handle:vertical:hover { background: #63636C; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip {
    background: #2C2C30; color: #F5F5F7; border: 1px solid #48484E;
    border-radius: 6px; padding: 4px 8px;
}
QLabel#hero { font-size: 20px; font-weight: 600; color: #F5F5F7; }
QLabel#metric { font-size: 20px; font-weight: 600; color: #F5F5F7; }
QLabel#section { font-size: 17px; font-weight: 600; color: #F5F5F7; }
QLabel#module { font-size: 15px; font-weight: 600; color: #F5F5F7; }
QLabel#statusText { font-size: 12px; font-weight: 500; color: #98989D; }
QListWidget#navigation { font-size: 13px; font-weight: 500; }
QLabel#rowTitle { font-size: 14px; font-weight: 600; }
QFrame#checkGroup { background: #1E1E22; border: 1px solid #303036; border-radius: 10px; }
QFrame#recentPanel { background: #1B1B1F; border: 1px solid #2E2E34; border-radius: 10px; }
QFrame#divider { color: #2E2E34; background: #2E2E34; }
QPushButton#configTile {
    background: #222226; border: 1px solid #34343A; border-radius: 10px;
    text-align: left; padding: 12px 16px;
}
QPushButton#textButton {
    background: transparent; border: none; padding: 4px 8px; min-height: 24px; color: #98989D;
}
QPushButton#textButton:hover { color: #F5F5F7; background: #2C2C32; border-radius: 6px; }
QListWidget#recentEvents { background: transparent; border: none; }
QListWidget#recentEvents::item { padding: 0; margin: 0; border-bottom: 1px solid #2A2A30; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #0A84FF;
}
"""


class TypographyLabel(QLabel):
    """Keep source text accessible while Qt rich text supplies real line spacing.

    Plain source is always escaped; only explicit RichText callers may supply HTML.
    QSS does not implement line-height for QLabel.
    """
    def __init__(self, text, kind=None):
        super().__init__()
        self._source_format = Qt.TextFormat.PlainText
        self._source_text = ""
        self._line_height = {"hero": 28, "title": 28, "section": 26,
                             "module": 26, "metric": 28, "value": 28,
                             "muted": 18, "badge": 18,
                             "statusText": 18}.get(kind, 21)
        if kind:
            self.setObjectName(kind)
        super().setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setText(text)

    def text(self):
        return self._source_text

    def setText(self, text):
        self._source_text = str(text)
        content = (self._source_text if self._source_format == Qt.TextFormat.RichText
                   else escape(self._source_text).replace("\n", "<br>"))
        super().setText(f'<p style="margin:0; line-height:{self._line_height}px; '
                        f'-qt-line-height-type:fixed;">{content}</p>')

    def setTextFormat(self, value):
        self._source_format = value
        self.setText(self._source_text)

    def textFormat(self):
        return self._source_format

    def clear(self):
        self.setText("")


def label(text, kind=None):
    return TypographyLabel(text, kind)


def card(title, text=""):
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(20, 16, 20, 16)
    layout.addWidget(label(title, "muted"))
    value = label(text, "value")
    layout.addWidget(value)
    return box, value
