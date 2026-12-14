"""Shared Apple macOS HIG native components for the five-page workspace."""
from PySide6.QtCore import Qt, Signal, QSize, QRectF
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame, QPushButton,
    QTableWidget, QHeaderView, QAbstractItemView, QCheckBox, QStackedWidget, QGraphicsView, QGraphicsScene, QComboBox)
from src.ui.theme import STYLE
from src.ui.icons import icon

WORKSPACE_STYLE = STYLE + """
QWidget {
    font-size: 13px;
    font-weight: 400;
    color: #F5F5F7;
    background: transparent;
}
QMainWindow, QWidget#workspace {
    background: #161618;
}
QStackedWidget { background: transparent; }
QFrame#topbar {
    background: #1C1C1F;
    border-bottom: 1px solid #2C2C31;
}
QFrame#surface {
    background: #222226;
    border: 1px solid #323238;
    border-radius: 12px;
}
QFrame#surface:focus { border-color: #0A84FF; }
ToolCard#surface:hover {
    background: #28282E;
    border: 1px solid #0A84FF;
}
QLabel#title { font-size: 20px; font-weight: 600; color: #F5F5F7; }
QLabel#module { font-size: 15px; font-weight: 600; color: #F5F5F7; }
QLabel#section { font-size: 16px; font-weight: 600; color: #F5F5F7; }
QLabel#muted { font-size: 12px; font-weight: 400; color: #98989D; }
QLabel#badge {
    font-size: 12px; font-weight: 500; color: #64D2FF;
    background: #16293D; border: 1px solid #244568; border-radius: 10px; padding: 3px 10px;
}
QLabel#value { font-size: 22px; font-weight: 600; color: #F5F5F7; }
QFrame#sidebar {
    background: #1B1B1E;
    border-right: 1px solid #2C2C31;
}
QListWidget#navigation {
    background: transparent; border: 0; border-radius: 0; font-size: 13px; font-weight: 500;
}
QListWidget#navigation::item {
    height: 38px; padding: 0 10px; margin: 2px 6px 4px 2px; border-radius: 8px; color: #D1D1D6;
}
QListWidget#navigation::item:hover {
    background: #26262B; color: #F5F5F7;
}
QListWidget#navigation::item:selected {
    background: #1D3557; color: #FFFFFF; font-weight: 600;
}
QPushButton {
    background: #2C2C31; border: 1px solid #3D3D44; border-radius: 8px;
    padding: 5px 12px; font-size: 13px; font-weight: 500; color: #F5F5F7; min-height: 22px;
}
QPushButton:hover { background: #36363D; border-color: #50505A; }
QPushButton:pressed { background: #404048; }
QPushButton:checked {
    background: #1D3557; border: 1px solid #0A84FF; color: #FFFFFF; font-weight: 600;
}
QPushButton#primary {
    background: #0A84FF; border: 1px solid #2E95FF; color: #FFFFFF; font-weight: 600;
}
QPushButton#primary:hover { background: #2492FF; border-color: #52A8FF; }
QPushButton#primary:pressed { background: #0071E3; }
QPushButton#outline {
    background: #25252A; border: 1px solid #44444C; color: #F5F5F7;
}
QPushButton#outline:hover { background: #2F2F36; border-color: #0A84FF; }
QPushButton#textButton { background: transparent; border: none; padding: 2px; min-height: 24px; color: #98989D; }
QPushButton#textButton:hover { background: #2E2E34; color: #F5F5F7; border-radius: 6px; }
QPushButton#danger {
    background: #3A1D20; border: 1px solid #7A2E34; color: #FF6961; font-weight: 600;
}
QPushButton:disabled, QPushButton#outline:disabled, QPushButton#primary:disabled, QPushButton#danger:disabled {
    background: #1F1F23; border-color: #2B2B30; color: #636366;
}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: #1B1B1F; border: 1px solid #38383E; border-radius: 8px;
    padding: 4px 10px; min-height: 22px; font-size: 13px; font-weight: 400; color: #F5F5F7;
}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover { border-color: #4B4B54; }
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #0A84FF; }
QComboBox::drop-down { width: 26px; border: 0; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: 0; }
QTableWidget {
    background: #1B1B1F; border: 1px solid #2F2F35; border-radius: 10px;
    gridline-color: #29292F; padding: 0;
    selection-background-color: #1D3557; selection-color: #FFFFFF; font-size: 13px;
}
QHeaderView::section {
    background: #232328; color: #98989D; padding: 6px 8px; border: 0;
    border-bottom: 1px solid #303036; font-size: 12px; font-weight: 600;
}
QTableWidget::item { padding: 5px 8px; border-bottom: 1px solid #25252B; }
QCheckBox { spacing: 8px; font-size: 13px; color: #EBEBF0; }
QCheckBox::indicator {
    width: 16px; height: 16px; border: 1px solid #54545C; border-radius: 4px; background: #1C1C20;
}
QCheckBox::indicator:hover { border-color: #0A84FF; }
QCheckBox::indicator:checked { background: #0A84FF; border-color: #0A84FF; }
QCheckBox::indicator:disabled { border-color: #323238; background: #1A1A1D; }
QFrame#divider { background: #2E2E34; max-height: 1px; min-height: 1px; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 1px 2px; }
QScrollBar::handle:horizontal { background: #48484F; min-width: 28px; border-radius: 3px; }
QScrollBar::handle:horizontal:hover { background: #63636C; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QListWidget#platforms { background: transparent; border: 0; }
QListWidget#platforms::item {
    padding: 0; margin: 0 0 6px 0; border: 1px solid #34343B; border-radius: 8px; background: #1C1C21;
}
QListWidget#platforms::item:hover { border-color: #484852; background: #232329; }
QListWidget#platforms::item:selected { border-color: #0A84FF; background: #1D3557; }
"""


def label(text, kind=None):
    from PySide6.QtWidgets import QLabel
    widget = QLabel(str(text))
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if kind:
        widget.setObjectName(kind)
    widget.setMinimumHeight(28 if kind == 'title' else 26 if kind == 'section' else 21 if kind in (None, 'module') else 18)
    return widget


def divider():
    item = QFrame()
    item.setObjectName('divider')
    return item


def heading(title, subtitle):
    row = QHBoxLayout()
    row.setSpacing(16)
    row.addWidget(label(title, 'title'))
    row.addWidget(label(subtitle, 'muted'), 1)
    return row


class Switch(QCheckBox):
    """Apple macOS / iOS style pill toggle with System Green active fill and tactile white thumb."""
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setFixedSize(48, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter, QColor, QPen
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        track = QRectF(2, 2, w - 4, h - 4)
        radius = track.height() / 2.0
        if not self.isEnabled():
            track_color = QColor('#235334') if self.isChecked() else QColor('#26262A')
            border_color = QColor('#2E2E34')
            thumb_color = QColor('#8E8E93')
        elif self.isChecked():
            track_color = QColor('#30D158')  # Apple System Green (Dark)
            border_color = QColor('#34C759')
            thumb_color = QColor('#FFFFFF')
        else:
            track_color = QColor('#39393D')  # Apple macOS Dark inactive switch fill
            border_color = QColor('#48484E')
            thumb_color = QColor('#FFFFFF')

        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, radius, radius)

        thumb_d = track.height() - 4.0
        thumb_x = (track.right() - 2.0 - thumb_d) if self.isChecked() else (track.left() + 2.0)
        thumb_y = track.top() + 2.0
        # Subtle drop shadow beneath thumb
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 70))
        painter.drawEllipse(QRectF(thumb_x, thumb_y + 1.0, thumb_d, thumb_d))
        painter.setBrush(thumb_color)
        painter.drawEllipse(QRectF(thumb_x, thumb_y, thumb_d, thumb_d))

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor('#0A84FF'), 2.0))
            painter.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), radius + 1, radius + 1)


def button(text, callback=None, asset=None, primary=False):
    b = QPushButton(text)
    if primary:
        b.setObjectName('primary')
    if asset:
        b.setIcon(icon(asset, color="#FFFFFF" if primary else "#EBEBF0"))
        b.setIconSize(QSize(17, 17))
    if callback:
        b.clicked.connect(callback)
    return b


class ToolCard(QFrame):
    activated = Signal()

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName('打开测谎识别模块')

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activated.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class DesignStack(QStackedWidget):
    """Keep hidden pages from enlarging the active page's scroll canvas."""
    def sizeHint(self):
        return self.minimumSize()

    def minimumSizeHint(self):
        return self.minimumSize()

    def hasHeightForWidth(self):
        return False

    def heightForWidth(self, width):
        return self.minimumHeight()


class UpwardComboBox(QComboBox):
    """A native popup above a bottom toolbar, outside the proxy's clip rect."""
    def showPopup(self):
        from PySide6.QtCore import QPoint
        popup = self.view().window()
        popup.setWindowFlag(Qt.WindowType.BypassGraphicsProxyWidget, True)
        super().showPopup()
        anchor = self.mapToGlobal(QPoint(0, 0))
        available = self.screen().availableGeometry()
        popup.move(max(available.left(), min(anchor.x(), available.right() - popup.width() + 1)),
                   max(available.top(), anchor.y() - popup.height() - 4))


class DesignViewport(QGraphicsView):
    """Scale the reference-sized native workspace without hiding its controls."""
    def __init__(self, widget):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setStyleSheet('QGraphicsView {border:0;background:transparent;}')
        self.scene_model = QGraphicsScene(self)
        self.setScene(self.scene_model)
        self.design_widget = widget
        self.proxy = self.scene_model.addWidget(widget)

    def fit_design(self):
        from PySide6.QtGui import QTransform
        size = self.design_widget.minimumSize()
        self.proxy.resize(size.width(), size.height())
        self.scene_model.setSceneRect(0, 0, size.width(), size.height())
        scale = min(self.viewport().width() / size.width(), self.viewport().height() / size.height())
        self.setTransform(QTransform.fromScale(scale, scale))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_design()


def surface(frame_type=QFrame):
    w = frame_type()
    w.setObjectName('surface')
    layout = QVBoxLayout(w)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(12)
    return w, layout


def page(title, subtitle):
    w = QWidget()
    layout = QVBoxLayout(w)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(18)
    layout.addWidget(label(title, 'title'))
    layout.addWidget(label(subtitle, 'muted'))
    return w, layout


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    t.verticalHeader().setDefaultSectionSize(36)
    t.setShowGrid(False)
    return t


def workspace_style(paths):
    asset_dir = paths.checked(paths.root / 'ui-icons')
    asset_dir.mkdir(parents=True, exist_ok=True)
    for name in ('chevron-down', 'chevron-up'):
        icon(name, color='#EBEBF0', size=14).pixmap(14, 14).save(str(asset_dir / (name + '.png')))
    icon('check', color='#FFFFFF', size=13).pixmap(13, 13).save(str(asset_dir / 'check-white.png'))
    down = (asset_dir / 'chevron-down.png').as_posix()
    up = (asset_dir / 'chevron-up.png').as_posix()
    chk = (asset_dir / 'check-white.png').as_posix()
    return WORKSPACE_STYLE + f"""
    QCheckBox::indicator:checked {{image:url("{chk}");}}
    QComboBox::down-arrow {{image:url("{down}");width:12px;height:12px;}}
    QSpinBox::up-button,QDoubleSpinBox::up-button {{subcontrol-origin:border;subcontrol-position:top right;width:24px;border-left:1px solid #323238;}}
    QSpinBox::down-button,QDoubleSpinBox::down-button {{subcontrol-origin:border;subcontrol-position:bottom right;width:24px;border-left:1px solid #323238;}}
    QSpinBox::up-arrow,QDoubleSpinBox::up-arrow {{image:url("{up}");width:11px;height:11px;}}
    QSpinBox::down-arrow,QDoubleSpinBox::down-arrow {{image:url("{down}");width:11px;height:11px;}}
    """


class DisclosureButton(QPushButton):
    def __init__(self, title, asset=None):
        super().__init__()
        self.setCheckable(True)
        self.setAccessibleName(title)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        if asset:
            glyph = label('')
            glyph.setPixmap(icon(asset, color='#98989D', size=20).pixmap(20, 20))
            row.addWidget(glyph)
            glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        title_label = label(title)
        title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(title_label, 1)
        self.arrow = label('')
        self.arrow.setFixedWidth(20)
        self.arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.arrow)
        self.toggled.connect(self.update_arrow)
        self.update_arrow(False)
        self.setStyleSheet(
            'QPushButton {background:#1C1C20; border:1px solid #303036; border-radius:8px; text-align:left;} '
            'QPushButton:hover {background:#24242A; border-color:#42424B;} '
            'QPushButton:checked {background:#25252C; border-color:#0A84FF;}'
        )

    def update_arrow(self, expanded):
        self.arrow.setPixmap(icon('chevron-down' if expanded else 'chevron-right', color='#98989D', size=16).pixmap(16, 16))
