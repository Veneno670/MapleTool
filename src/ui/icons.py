"""本地 Tabler SVG 图标，字体使用系统 Segoe UI 与微软雅黑 UI。"""
import ctypes
from functools import lru_cache
from pathlib import Path
from PySide6.QtCore import QByteArray, Qt, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QFontDatabase, QGuiApplication
from PySide6.QtSvg import QSvgRenderer


def load_fonts():
    # offscreen 平台不会自动枚举 Windows 字体；正常桌面字体由系统提供。
    for name in ("segoeui.ttf", "segoeuib.ttf", "msyh.ttc", "msyhbd.ttc"):
        path = Path("C:/Windows/Fonts") / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))


def use_app_icon(app):
    """窗口图标；单独的 AppUserModelID 让任务栏显示它，而不是 pythonw 的空白图标。"""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MapleTool.App")
    except (AttributeError, OSError):
        pass
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets/app.ico")))


@lru_cache(maxsize=64)
def icon(name, color="#a9bfce", size=24):
    raw = (Path(__file__).parent / "assets/icons" / (name + ".svg")).read_bytes()
    renderer = QSvgRenderer(QByteArray(raw.replace(b"currentColor", color.encode("ascii"))))
    screen = QGuiApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen else 1.
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)
