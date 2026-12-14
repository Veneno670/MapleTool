"""Select nameplate, its name text, full body, feet and hat from one explicitly connected raw game frame."""
from PySide6.QtCore import Qt,Signal,QPointF
from PySide6.QtGui import QImage,QPixmap,QPen,QPolygonF,QColor
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QGraphicsView,QGraphicsScene,QDialogButtonBox,QComboBox
from src.ui.theme import STYLE
from src.ui.workspace.widgets import label,button


class CaptureView(QGraphicsView):
    selected=Signal(object)
    def __init__(self,image):
        super().__init__();self.image=image;self.point_mode=False;self.origin=None;self.mark=None
        scene=QGraphicsScene(self);self.setScene(scene)
        h,w,_=image.shape
        q=QImage(image.data,w,h,image.strides[0],QImage.Format.Format_BGR888).copy()
        scene.addPixmap(QPixmap.fromImage(q));scene.setSceneRect(0,0,w,h)
        # Keep one screenshot pixel per viewport pixel for precise nameplate crops.
        self.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignTop)
        border=2*self.frameWidth()
        self.setMinimumSize(w+border,h+border)
    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:return
        point=self.mapToScene(event.position().toPoint())
        if not self.sceneRect().contains(point):return
        if self.point_mode:
            self.selected.emit((point.x(),point.y()));return
        self.origin=point
        if self.mark:self.scene().removeItem(self.mark)
        self.mark=self.scene().addRect(point.x(),point.y(),0,0,QPen(QColor('#0A84FF'),2))
    def mouseMoveEvent(self,event):
        if self.origin is None:return
        from PySide6.QtCore import QRectF
        target=self.mapToScene(event.position().toPoint())
        rect=QRectF(self.origin,target).normalized().intersected(self.sceneRect())
        self.mark.setRect(rect)
    def mouseReleaseEvent(self,event):
        if self.origin is None:return
        self.mouseMoveEvent(event);rect=self.mark.rect();self.origin=None
        self.selected.emit((int(rect.x()),int(rect.y()),int(rect.width()),int(rect.height())))


class ZoomRectView(QGraphicsView):
    """放大显示名牌截图，拖动框出名字文字；坐标为名牌截图像素。"""
    selected=Signal(object)
    ZOOM=8
    def __init__(self):
        super().__init__();self.setScene(QGraphicsScene(self));self.origin=None;self.mark=None
        self.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignTop)
    def set_image(self,image):
        self.scene().clear();self.origin=self.mark=None
        h,w,_=image.shape
        q=QImage(image.data,w,h,image.strides[0],QImage.Format.Format_BGR888).copy()
        self.scene().addPixmap(QPixmap.fromImage(q));self.scene().setSceneRect(0,0,w,h)
        self.resetTransform();self.scale(self.ZOOM,self.ZOOM)
        border=2*self.frameWidth()
        self.setMinimumSize(w*self.ZOOM+border,h*self.ZOOM+border)
    def _point(self,event):
        p=self.mapToScene(event.position().toPoint());r=self.sceneRect()
        return QPointF(min(max(p.x(),0.),r.width()),min(max(p.y(),0.),r.height()))
    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:return
        self.origin=self._point(event)
        if self.mark:self.scene().removeItem(self.mark)
        pen=QPen(QColor('#0A84FF'),2);pen.setCosmetic(True)
        self.mark=self.scene().addRect(self.origin.x(),self.origin.y(),0,0,pen)
    def mouseMoveEvent(self,event):
        if self.origin is None:return
        from PySide6.QtCore import QRectF
        self.mark.setRect(QRectF(self.origin,self._point(event)).normalized())
    def mouseReleaseEvent(self,event):
        if self.origin is None:return
        self.mouseMoveEvent(event);rect=self.mark.rect();self.origin=None
        x,y=round(rect.x()),round(rect.y())
        self.selected.emit((x,y,round(rect.right())-x,round(rect.bottom())-y))


class PolygonView(QGraphicsView):
    changed=Signal()
    def __init__(self):
        super().__init__();self.setScene(QGraphicsScene(self));self.points=[];self.mark=None
        self.setMinimumSize(420,320)
    def set_image(self,image):
        self.scene().clear();self.points=[];self.mark=None
        h,w,_=image.shape
        q=QImage(image.data,w,h,image.strides[0],QImage.Format.Format_BGR888).copy()
        self.scene().addPixmap(QPixmap.fromImage(q));self.scene().setSceneRect(0,0,w,h)
        self.set_zoom(4)
    def set_zoom(self,value):
        self.resetTransform();self.scale(value,value)
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.RightButton:
            self.undo();return
        if event.button()!=Qt.MouseButton.LeftButton:return
        p=self.mapToScene(event.position().toPoint())
        if 0<=p.x()<self.sceneRect().width() and 0<=p.y()<self.sceneRect().height():
            self.points.append((p.x(),p.y()));self.redraw()
    def undo(self):
        if self.points:self.points.pop();self.redraw()
    def clear_points(self):
        self.points=[];self.redraw()
    def redraw(self):
        if self.mark is not None:self.scene().removeItem(self.mark)
        pen=QPen(QColor('#0A84FF'),2);pen.setCosmetic(True)
        self.mark=self.scene().addPolygon(QPolygonF([QPointF(x,y) for x,y in self.points]),pen)
        self.changed.emit()


class TemplateCapture(QDialog):
    FIRST='第一步：找名字清晰、无遮挡的位置，框选完整名牌这一条（至少 48×8px，最高 55px）'
    STEPS=('第二步：在下方放大的名牌上拖动，只框住名字文字',
           '第三步：拖动框选整个人物（从帽子顶到名牌下沿），用于确定帽子和脚底的位置',
           '第四步：点击人物脚底中心，或直接点「使用默认脚点」（之后用运行日志自动标定）')
    HINT='名牌只框名字那一条，左右多框些底色；不含下方勋章/称号、公会、宠物或人物身体。使用同一张原始游戏截图；保存后重启生效。'
    def __init__(self,parent,profiles,name,image):
        super().__init__(parent);self.setWindowTitle('截取角色模板 · '+name)
        self.setStyleSheet(STYLE)
        self.profiles,self.name=profiles,name;self.image=image
        self.nametag=self.name_text=self.body=self.feet=None
        layout=QVBoxLayout(self);self.prompt=label(self.FIRST,'module');layout.addWidget(self.prompt)
        self.view=CaptureView(image);layout.addWidget(self.view,1)
        self.text_view=ZoomRectView();layout.addWidget(self.text_view);self.text_view.hide()
        self.polygon=PolygonView();layout.addWidget(self.polygon,1);self.polygon.hide()
        self.feature_controls=QHBoxLayout()
        self.zoom=QComboBox();self.zoom.addItems(['2 倍','4 倍','6 倍','8 倍']);self.zoom.setCurrentIndex(1)
        self.zoom.currentIndexChanged.connect(lambda i:self.polygon.set_zoom((2,4,6,8)[i]))
        self.direction=QComboBox();self.direction.addItems(['请选择截图中的朝向','朝左','朝右'])
        self.direction.currentIndexChanged.connect(self.feature_changed)
        self.undo=button('撤销顶点',self.polygon.undo);self.clear=button('清空多边形',self.polygon.clear_points)
        for widget in (self.zoom,self.direction,self.undo,self.clear):self.feature_controls.addWidget(widget);widget.hide()
        layout.addLayout(self.feature_controls);self.polygon.changed.connect(self.feature_changed)
        self.message=label(self.HINT,'muted');layout.addWidget(self.message)
        row=QHBoxLayout();row.addWidget(button('重新选择',self.reset))
        self.default_feet=button('使用默认脚点',self.use_default_feet);row.addWidget(self.default_feet);self.default_feet.hide()
        row.addStretch()
        self.buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存角色模板')
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.buttons.accepted.connect(self.save);self.buttons.rejected.connect(self.reject);row.addWidget(self.buttons);layout.addLayout(row)
        self.view.selected.connect(self.selected);self.text_view.selected.connect(self.text_selected)
        # Include the full-size screenshot plus the instructions and action row.
        layout.activate();self.resize(self.sizeHint())
    def reset(self):
        self.nametag=self.name_text=self.body=self.feet=None;self.view.point_mode=False;self.default_feet.hide()
        self.view.show();self.text_view.hide();self.polygon.hide();self.polygon.clear_points();self.direction.setCurrentIndex(0)
        for widget in (self.zoom,self.direction,self.undo,self.clear):widget.hide()
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.prompt.setText(self.FIRST);self.message.setText(self.HINT)
    def selected(self,value):
        if self.nametag is None:
            if min(value[2:])<2:self.message.setText('区域过小，请重新框选');return
            self.nametag=value;x,y,w,h=value
            self.text_view.set_image(self.image[y:y+h,x:x+w].copy());self.text_view.show()
            self.prompt.setText(self.STEPS[0])
            self.message.setText('名字文字用来核对是不是你：名牌两侧的云朵、花边等装饰不要框进去，文字上下左右各留 1～2 像素。')
        elif self.name_text is None:
            self.message.setText('请先在下方放大的名牌上框出名字文字')
        elif self.body is None:
            if min(value[2:])<2:self.message.setText('区域过小，请重新框选');return
            x,y,w,h=value;nx,ny,nw,nh=self.nametag
            if not (x<=nx and nx+nw<=x+w and y<ny and ny+nh<=y+h):
                self.message.setText('整身框需包含名牌，并从名牌上方的帽子开始');return
            self.body=value;self.prompt.setText(self.STEPS[2]);self.message.setText(self.HINT)
            self.view.point_mode=True;self.default_feet.show()
        elif self.feet is None:
            self.set_feet(value)
    def use_default_feet(self):
        """脚点按经验值放（名字文字中心往左 2px、文字下沿往上 20px），之后用 calibrate_feet 从运行日志修准。"""
        if self.nametag is None or self.body is None or self.feet is not None:return
        from src.player.feet_calibration import default_feet_offset
        nx,ny,nw,nh=self.nametag
        dx,dy=default_feet_offset((nw,nh),self.name_text)
        self.set_feet((nx+nw/2+dx,ny+nh/2+dy))
    def set_feet(self,value):
            x,y,w,h=self.body
            if not (x<=value[0]<x+w and y<=value[1]<y+h):
                self.message.setText('脚底中心必须在刚刚选择的全身框内');return
            self.feet=value;self.default_feet.hide()
            self.polygon.set_image(self.image[y:y+h,x:x+w].copy())
            self.zoom.setCurrentIndex(1);self.view.hide();self.polygon.show()
            for widget in (self.zoom,self.direction,self.undo,self.clear):widget.show()
            self.prompt.setText('第五步：在放大全身图上点击顶点圈出帽子或其他稳定特征，再选择截图中的朝向')
            self.message.setText('圈稳定且较独特的部位（如帽子），不要只圈一块纯色；避开背景、宠物、技能特效和其他人物。'
                                 '至少三个顶点，末点自动连回起点，右键撤销。换外观后需要重新截取。')
            self.feature_changed()
    def text_selected(self,value):
        if self.nametag is None or self.name_text is not None:return
        if min(value[2:])<4:self.message.setText('名字文字框过小，请重新框选');return
        self.name_text=value;self.text_view.hide()
        self.prompt.setText(self.STEPS[1]);self.message.setText(self.HINT)
    def feature_changed(self,*args):
        valid=False
        if self.body is not None and self.feet is not None and self.direction.currentIndex()>0:
            from src.player.templates import polygon_mask
            try:
                polygon_mask(self.polygon.points,self.body[2],self.body[3]);valid=True
            except ValueError:pass
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(valid)
    def save(self):
        try:
            if not self.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled():
                raise ValueError('请完成帽子多边形和朝向选择')
            self.profiles.capture(self.name,self.image,self.nametag,name_text=self.name_text,feet=self.feet,
                                  body=self.body,feature_polygon=self.polygon.points,
                                  feature_facing=('left' if self.direction.currentIndex()==1 else 'right'))
            self.accept()
        except (OSError,ValueError) as exc:self.message.setText('保存失败：'+str(exc))
