"""Shared native components for the approved five-page workspace."""
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame, QPushButton,
    QTableWidget, QHeaderView, QAbstractItemView, QCheckBox, QStackedWidget, QGraphicsView, QGraphicsScene, QComboBox)
from src.ui.theme import STYLE
from src.ui.icons import icon

WORKSPACE_STYLE = STYLE + """
QWidget {font-size:14px; font-weight:400; color:#dce8ef; background:transparent;}
QMainWindow, QWidget#workspace {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #091e2b,stop:0.5 #001e2d,stop:1 #031b27);}
QStackedWidget {background:transparent;}
QFrame#topbar {background:#081f2c; border-bottom:1px solid #254554;}
QFrame#surface {background:rgba(4,26,39,90); border:1px solid #234859; border-radius:5px;}
QFrame#surface:focus {border-color:#40dfc5;}
QLabel#title {font-size:20px; font-weight:600; color:#f3f7fa;}
QLabel#module {font-size:16px;font-weight:600;}
QLabel#section {font-size:18px; font-weight:600; color:#f0f6f9;}
QLabel#muted {font-size:12px; font-weight:400; color:#a3b8c8;}
QLabel#badge {font-size:12px; font-weight:500; color:#57d8c4; background:#103b3e; border-radius:5px; padding:5px 12px;}
QLabel#value {font-size:22px; font-weight:600; color:#e7f1f5;}
QFrame#sidebar {background:#092331;}
QListWidget#navigation {background:transparent; border:0; border-radius:0; font-size:14px;font-weight:500;}
QListWidget#navigation::item {height:44px; padding:0 12px; margin:0px 4px 8px 4px; border-radius:7px;}
QListWidget#navigation::item:selected {background:#185453; color:#78efda;}
QPushButton {background:#152f40; border:1px solid #36586c; border-radius:6px; padding:5px 12px; font-size:14px; font-weight:500; min-height:22px;}
QPushButton:hover {background:#204858; border-color:#46b7b0;}
QPushButton:checked, QPushButton#primary {background:#3edcc1; border:1px solid #42e5ca; color:#052a2b;}
QPushButton#outline {background:#10343e; border:1px solid #31d9cf; color:#dcffff;}
QPushButton#textButton {background:transparent;border:none;padding:2px;min-height:24px;}
QPushButton#danger, QPushButton#danger:disabled {background:#9c3442; border:1px solid #ca5360; color:#ffe6ea;}
QPushButton:disabled {background:#102b3b; border-color:#284555; color:#748d9d;}
QPushButton#outline:disabled {background:#102b3b; border-color:#284555; color:#748d9d;}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {background:#071f2d; border:1px solid #36596c; border-radius:5px; padding:4px 10px; min-height:22px; font-size:14px; font-weight:400;}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {border-color:#36daca;}
QComboBox::drop-down {width:26px; border:0;}
QScrollArea, QScrollArea > QWidget > QWidget {background:transparent; border:0;}
QTableWidget {background:#08212f; border:1px solid #244959; border-radius:5px; gridline-color:#193d4c; padding:0; selection-background-color:#175450; font-size:14px;}
QHeaderView::section {background:#123043; color:#adc4d3; padding:6px; border:0; font-size:13px;}
QTableWidget::item {padding:5px; border-bottom:1px solid #163947;}
QCheckBox {spacing:8px;font-size:14px;}
QCheckBox::indicator {width:16px;height:16px; border:1px solid #6f8e9e; border-radius:3px; background:#102b3b;}
QCheckBox::indicator:checked {background:#39dfc2; border-color:#59ebd1;}
QCheckBox::indicator:disabled {border-color:#3b5667;}
QFrame#divider {background:#224351;max-height:1px;min-height:1px;}
QScrollBar:horizontal {background:#092330;height:10px;margin:0;}
QScrollBar::handle:horizontal {background:#365668;min-width:28px;border-radius:4px;}
QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {width:0;}
QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal {background:transparent;}
QListWidget#platforms {background:transparent;border:0;}
QListWidget#platforms::item {padding:0;margin:0 0 6px 0;border:1px solid #33586d;border-radius:6px;background:#132f40;}
QListWidget#platforms::item:selected {border-color:#32ddc9;background:#154441;}
"""
WORKSPACE_STYLE += 'QCheckBox::indicator:checked {image:url("' + (Path(__file__).parents[1] / 'assets/icons/check.svg').as_posix() + '");}'


def label(text, kind=None):
    from PySide6.QtWidgets import QLabel
    widget = QLabel(str(text))
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if kind:
        widget.setObjectName(kind)
    widget.setMinimumHeight(28 if kind=='title' else 26 if kind=='section' else 21 if kind in (None,'module') else 18)
    return widget


def divider():
    item = QFrame()
    item.setObjectName('divider')
    return item


def heading(title, subtitle):
    row = QHBoxLayout()
    row.setSpacing(18)
    row.addWidget(label(title, 'title'))
    row.addWidget(label(subtitle, 'muted'), 1)
    return row


class Switch(QCheckBox):
    """Accessible native checkable control rendered with library toggle assets."""
    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setFixedSize(48,28)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, event):
        # Native checkable widget chrome: preserve QCheckBox semantics and keyboard handling.
        from PySide6.QtGui import QPainter, QColor
        from PySide6.QtCore import QRectF
        painter=QPainter(self); painter.scale(self.width()/66,self.height()/38); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#00dcb4' if self.isChecked() else '#355568'))
        painter.drawRoundedRect(QRectF(1,3,64,34),17,17)
        painter.setBrush(QColor('#f2fffc' if self.isEnabled() else '#92a8ae'))
        painter.drawEllipse(QRectF(34 if self.isChecked() else 4,6,28,28))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush); painter.setPen(QColor('#90ffea')); painter.drawRoundedRect(QRectF(0,1,65,36),18,18)



def button(text, callback=None, asset=None, primary=False):
    b = QPushButton(text)
    if asset:
        b.setIcon(icon(asset, color="#bad2df"))
        b.setIconSize(__import__("PySide6.QtCore",fromlist=["QSize"]).QSize(18,18))
    if primary:
        b.setObjectName('primary')
        if asset:b.setIcon(icon(asset,color='#052a2b'))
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
        popup.move(max(available.left(), min(anchor.x(), available.right()-popup.width()+1)),
                   max(available.top(), anchor.y()-popup.height()-4))


class DesignViewport(QGraphicsView):
    """Scale the reference-sized native workspace without hiding its controls.

    QGraphicsProxyWidget retains native input, focus, popup and accessibility
    behavior; this is a live widget tree, not a screenshot of the interface.
    """
    def __init__(self, widget):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignTop)
        self.setStyleSheet('QGraphicsView {border:0;background:transparent;}')
        self.scene_model=QGraphicsScene(self); self.setScene(self.scene_model)
        self.design_widget=widget; self.proxy=self.scene_model.addWidget(widget)

    def fit_design(self):
        from PySide6.QtGui import QTransform
        size=self.design_widget.minimumSize()
        self.proxy.resize(size.width(),size.height())
        self.scene_model.setSceneRect(0,0,size.width(),size.height())
        scale=min(self.viewport().width()/size.width(),self.viewport().height()/size.height())
        self.setTransform(QTransform.fromScale(scale,scale))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.fit_design()


def surface(frame_type=QFrame):
    w = frame_type()
    w.setObjectName('surface')
    layout = QVBoxLayout(w)
    layout.setContentsMargins(12, 12, 12, 12)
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
    asset_dir=paths.checked(paths.root/'ui-icons')
    asset_dir.mkdir(parents=True,exist_ok=True)
    for name in ('chevron-down','chevron-up'):
        icon(name,color='#e0eff7',size=14).pixmap(14,14).save(str(asset_dir/(name+'.png')))
    down=(asset_dir/'chevron-down.png').as_posix(); up=(asset_dir/'chevron-up.png').as_posix()
    return WORKSPACE_STYLE + f"""
    QComboBox::down-arrow {{image:url("{down}");width:12px;height:12px;}}
    QSpinBox::up-button,QDoubleSpinBox::up-button {{subcontrol-origin:border;subcontrol-position:top right;width:26px;border-left:1px solid #274657;}}
    QSpinBox::down-button,QDoubleSpinBox::down-button {{subcontrol-origin:border;subcontrol-position:bottom right;width:26px;border-left:1px solid #274657;}}
    QSpinBox::up-arrow,QDoubleSpinBox::up-arrow {{image:url("{up}");width:12px;height:12px;}}
    QSpinBox::down-arrow,QDoubleSpinBox::down-arrow {{image:url("{down}");width:12px;height:12px;}}
    """


class DisclosureButton(QPushButton):
    def __init__(self, title, asset=None):
        super().__init__()
        self.setCheckable(True)
        self.setAccessibleName(title)
        row=QHBoxLayout(self); row.setContentsMargins(10,5,10,5)
        if asset:
            glyph=label(''); glyph.setPixmap(icon(asset,size=24).pixmap(24,24)); row.addWidget(glyph)
            glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        title_label=label(title); title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents); row.addWidget(title_label,1)
        self.arrow=label(''); self.arrow.setFixedWidth(20); self.arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents); row.addWidget(self.arrow)
        self.toggled.connect(self.update_arrow); self.update_arrow(False)
        self.setStyleSheet('QPushButton {background:#082330;text-align:left;} QPushButton:checked {background:#0c2e3c;}')

    def update_arrow(self, expanded):
        self.arrow.setPixmap(icon('chevron-down' if expanded else 'chevron-right',size=18).pixmap(18,18))
