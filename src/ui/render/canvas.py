"""巡逻编辑器的地图画布：显示地图与平台、点选平台/站点/吃花位、缩放。"""
from html import escape
import math

from PySide6.QtCore import Qt, Signal, QRectF, QPointF
from PySide6.QtGui import QColor, QPen, QPainter, QPainterPath, QFont, QPolygonF, QBrush
from PySide6.QtWidgets import QGraphicsView, QGraphicsScene

from src.ui.render.routes import ACTION_NAMES
from src.ui.theme import UI_FONT_FAMILIES


class RenderCanvas(QGraphicsView):
    picked = Signal(int)
    point_picked = Signal(int, float)   # 点击平台的世界 x：设站点或吃花位

    def __init__(self):
        super().__init__()
        self.avoid_caption_overlap = False
        self._caption_rects = []
        self.graphics_scene = QGraphicsScene(self)
        self.setScene(self.graphics_scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setMouseTracking(True)
        self.setBackgroundBrush(QColor("#141417"))
        self.bundle = None
        self.image = None
        self.selected = []
        self.plan = None
        self.active = None
        self.hover = None
        self.single_mode = False
        self.anchor = None          # 单平台：SinglePlan.summary()，画站点、吃花位与容差带
        self.multi_flower = None    # 双平台闭环：(platform_id, x) 跨台吃花位标记
        self.world_rect = QRectF()
        self.demo_frame = None
        self.demo_marker = None

    def drawBackground(self, painter, rect):
        if not getattr(self, 'workspace_checker', False):
            return super().drawBackground(painter, rect)
        from PySide6.QtGui import QPixmap, QTransform
        if not hasattr(self, '_checker_brush'):
            tile = QPixmap(64, 64)
            tile.fill(QColor('#18181C'))
            tile_painter = QPainter(tile)
            tile_painter.fillRect(32, 0, 32, 32, QColor('#1F1F24'))
            tile_painter.fillRect(0, 32, 32, 32, QColor('#1F1F24'))
            tile_painter.end()
            self._checker_brush = QBrush(tile)
        brush = QBrush(self._checker_brush)
        origin = self.image[1] if self.image else (0, 0)
        brush.setTransform(QTransform.fromTranslate(*origin))
        painter.fillRect(rect, brush)

    def pen(self, color, width=2, dash=False):
        pen = QPen(QColor(color), width)
        pen.setCosmetic(True)
        if dash:
            pen.setStyle(Qt.PenStyle.DashLine)
        return pen

    def line(self, points, color, width=2, dash=False):
        path = QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        return self.scene().addPath(path, self.pen(color, width, dash))

    def caption(self, text, x, y, color="#F5F5F7", align_right=False, centered=False):
        if getattr(self, 'workspace_checker', False):
            if text.startswith('x='):
                return
            if ' · P' in text:
                text = text.split(' · ', 1)[1]
        item = self.scene().addText(text)
        font = QFont()
        font.setFamilies(list(UI_FONT_FAMILIES))
        font.setPixelSize(13)
        item.setFont(font)
        item.setHtml(f'<span style="background-color:#1C1C21;color:{color};">{escape(text)}</span>')
        item.setDefaultTextColor(QColor(color))
        item.setFlag(item.GraphicsItemFlag.ItemIgnoresTransformations)
        if getattr(self, 'workspace_checker', False):
            from PySide6.QtWidgets import QGraphicsRectItem
            item.setHtml(f'<span style="color:#F5F5F7;">{escape(text)}</span>')
            box = QGraphicsRectItem(item.boundingRect(), item)
            box.setPen(self.pen('#3D5A80', 1))
            box.setBrush(QColor('#1C1C22'))
            box.setZValue(-1)
            box.setFlag(box.GraphicsItemFlag.ItemStacksBehindParent)
        offset = item.boundingRect().width() / max(self.transform().m11(), .01) if align_right else 0
        if centered:
            offset = item.boundingRect().width() / max(self.transform().m11(), .01) / 2
        item.setPos(x - offset, y)
        if self.avoid_caption_overlap:
            scale = max(self.transform().m11(), .01)
            bounds = item.boundingRect()
            for _ in range(len(self._caption_rects) + 1):
                pos = self.mapFromScene(item.pos())
                rect = QRectF(pos.x(), pos.y(), bounds.width(), bounds.height()).adjusted(-2, -2, 2, 2)
                if not any(rect.intersects(previous) for previous in self._caption_rects):
                    break
                item.setY(item.y() - (bounds.height() + 4) / scale)
            self._caption_rects.append(rect)
        item.setZValue(10)

    def route_position(self, points, fraction):
        segments = [(a, b, math.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(points, points[1:])]
        total = sum(length for _, _, length in segments)
        distance = total * fraction
        for a, b, length in segments:
            if length <= 1e-9:
                continue
            if distance <= length:
                dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
                return a[0] + dx * distance, a[1] + dy * distance, dx, dy, total
            distance -= length
        return None

    def directed_line(self, points, color, width=2, dash=False):
        self.line(points, color, width, dash)
        scale = max(self.transform().m11(), .01)
        middle = self.route_position(points, .5)
        if middle is None:
            return
        pixels = middle[4] * scale
        count = max(1, min(12, int(pixels / 150)))
        size = min(9, pixels / 3) / scale
        for i in range(count):
            x, y, dx, dy, _ = self.route_position(points, (i + 1) / (count + 1))
            tip = QPointF(x + dx * size * .6, y + dy * size * .6)
            back = QPointF(x - dx * size * .6, y - dy * size * .6)
            wing = QPointF(-dy * size * .5, dx * size * .5)
            marker = self.scene().addPolygon(QPolygonF([tip, back + wing, back - wing]),
                                             self.pen("#141417", 1), QBrush(QColor(color)))
            marker.setZValue(5)

    def redraw(self):
        self.scene().clear()
        self.demo_marker = None
        self._caption_rects = []
        if not self.bundle:
            return
        graph = self.bundle.graph
        if self.image:
            pix, origin = self.image
            item = self.scene().addPixmap(pix)
            item.setPos(*origin)
            item.setOpacity(.85)
            self.world_rect = QRectF(*origin, pix.width(), pix.height())
        else:
            coords = [(s.x1, s.y1, s.x2, s.y2) for p in graph.platforms.values() for s in p.segments]
            self.world_rect = QRectF(
                min(s[0] for s in coords) - 60, min(s[1] for s in coords) - 80,
                max(s[2] for s in coords) - min(s[0] for s in coords) + 120,
                max(s[3] for s in coords) - min(s[1] for s in coords) + 180)
        for p in graph.platforms.values():
            chosen = p.id in self.selected
            hover = p.id == self.hover
            points = [(p.segments[0].x1, p.segments[0].y1), *((s.x2, s.y2) for s in p.segments)]
            if chosen or hover or not getattr(self, 'workspace_checker', False):
                self.line(points, "#800A84FF" if chosen else "#FFD60A" if hover else "#5E5E66",
                          12 if chosen else 6 if hover else 1)
            if chosen or hover:
                self.line(points, "#64D2FF" if chosen else "#FFE66D", 2)
                for x, y in (points[0], points[-1]):
                    self.line([(x, y - 18), (x, y + 18)], "#64D2FF", 3)
                order = f"{self.selected.index(p.id) + 1} · " if chosen and not self.single_mode else ""
                cx = (p.x_min + p.x_max) / 2
                label_offset = 85 / max(self.transform().m11(), .01) if chosen and self.single_mode and self.plan else 85
                self.caption(f"{order}P{p.id} · {p.x_max - p.x_min:g} px", cx, p.surface_y_at(cx) - label_offset, "#64D2FF")
                if hover or (self.selected and p.id == self.selected[0]):
                    self.caption(f"x={p.x_min:g}", *points[0])
                    self.caption(f"x={p.x_max:g}", *points[-1], align_right=True)
        if self.plan and self.single_mode:
            self.draw_chase_range()
        elif self.plan:
            for index, action in enumerate(self.plan.actions):
                points = action.points
                if action.kind in ("walk", "sweep"):
                    lane = -8 if points[-1][0] > points[0][0] else 8
                    points = tuple((x, y + lane / max(self.transform().m11(), .01)) for x, y in points)
                self.directed_line(points, "#FFD60A" if index == self.active else "#FF9F0A",
                                   5 if index == self.active else 2, action.kind not in ("walk", "sweep"))
            if not self.single_mode and self.active is not None and self.active < len(self.plan.actions):
                a = self.plan.actions[self.active]
                self.caption(f"{self.active + 1} · {ACTION_NAMES[a.kind]}", *a.points[0], "#FFD60A")
        self.draw_anchor()
        self.draw_multi_flower()
        self.scene().setSceneRect(self.world_rect)
        self.draw_demo_marker()

    def draw_chase_range(self):
        anchor = self.anchor
        if (not anchor or not anchor.get("endpoints") or not self.bundle
                or anchor["platform_id"] not in self.bundle.graph.platforms):
            return
        p = self.bundle.graph.platforms[anchor["platform_id"]]
        left, right = anchor["endpoints"][0], anchor["endpoints"][-1]
        scale = max(self.transform().m11(), .01)
        points = [(left, p.surface_y_at(left)), (right, p.surface_y_at(right))]
        self.line(points, "#64D2FF", 5)
        for x, y in points:
            self.line([(x, y - 12 / scale), (x, y + 12 / scale)], "#64D2FF", 3)
        title = "追怪范围" if anchor.get("chase_on_platform") else "追怪范围（追怪关）"
        self.caption(f"{title} {left:g} ↔ {right:g} · {right - left:g} px", (left + right) / 2,
                     p.surface_y_at((left + right) / 2) + 14 / scale, "#64D2FF", centered=True)

    def draw_anchor(self):
        anchor = self.anchor
        if (not anchor or anchor.get("x") is None or not self.bundle
                or anchor["platform_id"] not in self.bundle.graph.platforms):
            return
        p = self.bundle.graph.platforms[anchor["platform_id"]]
        marks = [("站点", anchor["x"], anchor["tolerance_px"], "#FF375F", "#FF9EB5", 70)]
        if anchor.get("flower_x") is not None:
            same = abs(anchor["flower_x"] - anchor["x"]) < 1
            marks.append(("吃花位", anchor["flower_x"], anchor.get("flower_tolerance_px") or anchor["tolerance_px"],
                          "#30D158", "#8BF0A3", 100 if same else 70))
        scale = max(self.transform().m11(), .01)
        for title, x, tol, color, text, lift in marks:
            lo, hi = max(p.x_min, x - tol), min(p.x_max, x + tol)
            band = [(lo, p.surface_y_at(lo)), (hi, p.surface_y_at(hi))]
            self.line(band, "#90" + color[1:], 16)
            y = p.surface_y_at(x)
            self.line([(x, y - 40 / scale), (x, y + 8 / scale)], color, 3)
            dot = self.scene().addEllipse(-7, -7, 14, 14, self.pen("#FFFFFF", 2), QBrush(QColor(color)))
            dot.setFlag(dot.GraphicsItemFlag.ItemIgnoresTransformations)
            dot.setPos(x, y - 40 / scale)
            dot.setZValue(15)
            self.caption(f"{title} X {x:g} · ±{tol:g}px", x, y - lift / scale, text, centered=True)

    def draw_multi_flower(self):
        if self.single_mode or not self.multi_flower or not self.bundle:
            return
        pid, fx = self.multi_flower
        if pid not in self.bundle.graph.platforms or pid not in self.selected:
            return
        p = self.bundle.graph.platforms[pid]
        fx = min(max(float(fx), p.x_min), p.x_max)
        scale = max(self.transform().m11(), .01)
        y = p.surface_y_at(fx)
        self.line([(fx, y - 40 / scale), (fx, y + 8 / scale)], "#30D158", 3)
        dot = self.scene().addEllipse(-7, -7, 14, 14, self.pen("#FFFFFF", 2), QBrush(QColor("#30D158")))
        dot.setFlag(dot.GraphicsItemFlag.ItemIgnoresTransformations)
        dot.setPos(fx, y - 40 / scale)
        dot.setZValue(15)
        self.caption(f"吃花位 P{pid} · X {fx:g}", fx, y - 72 / scale, "#8BF0A3", centered=True)

    def draw_demo_marker(self):
        if self.demo_frame is None:
            return
        if self.demo_marker is None:
            self.demo_marker = self.scene().addEllipse(-7, -7, 14, 14, self.pen("#0A84FF", 3), QBrush(QColor("#FFFFFF")))
            self.demo_marker.setFlag(self.demo_marker.GraphicsItemFlag.ItemIgnoresTransformations)
            self.demo_marker.setZValue(20)
            arrow = self.scene().addPolygon(QPolygonF([QPointF(17, 0), QPointF(10, -4), QPointF(10, 4)]),
                                           self.pen("#0A84FF", 1), QBrush(QColor("#0A84FF")))
            arrow.setParentItem(self.demo_marker)
        self.demo_marker.setPos(*self.demo_frame.position)
        dx, dy = self.demo_frame.direction
        self.demo_marker.setRotation(math.degrees(math.atan2(dy, dx)))
        self.demo_marker.setToolTip(f"离线模拟点 · X {self.demo_frame.position[0]:.1f} · Y {self.demo_frame.position[1]:.1f}")

    def set_demo_frame(self, frame):
        changed = (frame.index if frame else None) != self.active
        self.demo_frame = frame
        self.active = frame.index if frame else None
        if changed or frame is None:
            self.redraw()
        else:
            self.draw_demo_marker()

    def fit(self):
        if not self.world_rect.isEmpty():
            self.fitInView(self.world_rect, Qt.AspectRatioMode.KeepAspectRatio)
            self.redraw()

    def zoom(self, factor):
        if .08 <= self.transform().m11() * factor <= 4:
            self.scale(factor, factor)
            self.redraw()

    def locate(self, pid):
        p = self.bundle.graph.platforms[pid]
        ys = [y for s in p.segments for y in (s.y1, s.y2)]
        self.fitInView(QRectF(p.x_min - 100, min(ys) - 180, p.x_max - p.x_min + 200, max(ys) - min(ys) + 360),
                       Qt.AspectRatioMode.KeepAspectRatio)
        self.redraw()

    def hit(self, pos):
        if not self.bundle:
            return None
        point = self.mapToScene(pos)
        tolerance = 12 / max(self.transform().m11(), .01)
        options = []
        for p in self.bundle.graph.platforms.values():
            sy = p.surface_y_at(point.x())
            if sy is not None and abs(sy - point.y()) <= tolerance:
                options.append((abs(sy - point.y()), p.id))
        return min(options)[1] if options else None

    def mousePressEvent(self, event):
        self.press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        point = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and (point - getattr(self, "press", point)).manhattanLength() < 5:
            pid = self.hit(point)
            if pid is not None:
                self.picked.emit(pid)
                self.point_picked.emit(pid, float(self.mapToScene(point).x()))
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        pid = self.hit(event.position().toPoint())
        if pid != self.hover and not event.buttons():
            self.hover = pid
            self.redraw()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hover = None
        self.redraw()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        scale = self.transform().m11() * factor
        if .08 <= scale <= 4:
            self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
            self.zoom(factor)
        event.accept()
