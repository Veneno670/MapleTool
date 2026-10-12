"""本地 Tabler SVG 图标，字体使用系统微软雅黑。"""
from functools import lru_cache
from pathlib import Path
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPixmap, QPainter, QFontDatabase
from PySide6.QtSvg import QSvgRenderer


def load_fonts():
    # offscreen 平台不会自动枚举 Windows 字体；正常桌面字体由系统提供。
    for name in ("msyh.ttc", "msyhbd.ttc"):
        path = Path("C:/Windows/Fonts") / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))


@lru_cache(maxsize=64)
def icon(name, color="#a9bfce", size=24):
    raw = (Path(__file__).parent / "assets/icons" / (name + ".svg")).read_bytes()
    renderer = QSvgRenderer(QByteArray(raw.replace(b"currentColor", color.encode("ascii"))))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return QIcon(pixmap)
