"""统一视觉样式与轻量组件。"""
from html import escape

from PySide6.QtWidgets import QLabel, QFrame, QVBoxLayout
from PySide6.QtCore import Qt

UI_FONT_FAMILIES = ("Segoe UI", "Microsoft YaHei UI")

STYLE = """
QWidget { color: #dfe8f1; font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 14px; font-weight: 400; }
QMainWindow, QStackedWidget { background: #101923; }
QFrame#card { background: #192532; border: 1px solid #2b3c4d; border-radius: 12px; }
QLabel#muted { color: #93a8ba; font-size: 12px; font-weight: 400; }
QLabel#title { font-size: 20px; font-weight: 600; color: #f2f6fa; }
QLabel#value { font-size: 20px; font-weight: 600; color: #78dec5; }
QLabel#badge { font-size: 12px; font-weight: 500; color: #8ce5ce; background: #1b3a36; border-radius: 8px; padding: 8px 12px; }
QPushButton { font-size: 14px; font-weight: 500; background: #253747; border: 1px solid #3d5366; border-radius: 7px; padding: 9px 16px; }
QPushButton:hover { background: #344e61; }
QPushButton:disabled { color: #6c7e8f; background: #1b2936; border-color: #2b3c4d; }
QPushButton#primary { background: #54c9ac; color: #10251f; border: none; font-weight: 500; }
QPushButton#danger { background: #59303d; color: #ffbfca; border: 1px solid #a65364; font-weight: 500; }
QPushButton#primary:disabled, QPushButton#danger:disabled { color: #6c7e8f; background: #1b2936; border: 1px solid #2b3c4d; }
QComboBox, QSpinBox, QLineEdit { background: #111e2a; border: 1px solid #3b5064; border-radius: 6px; padding: 7px; min-height: 22px; }
QComboBox QAbstractItemView { background: #1b2b3b; color: #dfe8f1; selection-background-color: #325c66; }
QListWidget { background: #13202c; border: none; border-radius: 10px; outline: none; }
QListWidget::item { padding: 14px 12px; margin: 3px 5px; border-radius: 7px; }
QListWidget::item:selected { background: #264a49; color: #9debd7; }
QPlainTextEdit, QTextEdit, QTableWidget { background: #101c28; border: 1px solid #2d4355; border-radius: 7px; padding: 7px; }
QHeaderView::section { background: #243646; padding: 8px; border: none; }
QCheckBox { spacing: 8px; }
QScrollArea { border: none; background: #101923; }
QScrollArea > QWidget > QWidget { background: #101923; }
QScrollBar:vertical { background: #15232f; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #3b5668; min-height: 28px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { background: #26394b; color: #eef6ff; border: 1px solid #486276; }
QLabel#hero { font-size: 20px; font-weight: 600; color: #f1f6fa; }
QLabel#metric { font-size: 20px; font-weight: 600; color: #dcebf5; }
QLabel#section { font-size: 18px; font-weight: 600; }
QLabel#module { font-size: 16px; font-weight: 600; }
QLabel#statusText { font-size: 12px; font-weight: 500; }
QListWidget#navigation { font-size: 14px; font-weight: 500; }
QLabel#rowTitle { font-size: 14px; font-weight: 600; }
QFrame#checkGroup { background: #152330; border: 1px solid #2b4255; border-radius: 8px; }
QFrame#recentPanel { background: #121f2b; border: 1px solid #263b4c; border-radius: 8px; }
QFrame#divider { color: #2a4153; }
QPushButton#configTile { background: #182938; border: 1px solid #334e64; border-radius: 8px; text-align: left; padding: 12px 16px; }
QPushButton#textButton { background: transparent; border: none; padding: 4px 8px; min-height: 24px; color: #9fb7c8; }
QListWidget#recentEvents { background: transparent; border: none; }
QListWidget#recentEvents::item { padding: 0; margin: 0; border-bottom: 1px solid #243849; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus { border: 1px solid #79e1c8; }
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
