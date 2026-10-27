"""Select nameplate, medal, full body and feet from one explicitly connected raw game frame."""
from PySide6.QtCore import Qt,Signal,QPointF
from PySide6.QtGui import QImage,QPixmap,QPen,QPolygonF
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QGraphicsView,QGraphicsScene,QDialogButtonBox,QComboBox
from src.ui.workspace_widgets import label,button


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
        self.mark=self.scene().addRect(point.x(),point.y(),0,0,QPen(Qt.GlobalColor.cyan,2))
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
        pen=QPen(Qt.GlobalColor.cyan,2);pen.setCosmetic(True)
        self.mark=self.scene().addPolygon(QPolygonF([QPointF(x,y) for x,y in self.points]),pen)
        self.changed.emit()


class TemplateCapture(QDialog):
    def __init__(self,parent,profiles,name,image):
        super().__init__(parent);self.setWindowTitle('截取角色模板 · '+name)
        self.profiles,self.name=profiles,name;self.image=image;self.boxes=[];self.feet=None
        layout=QVBoxLayout(self);self.prompt=label('第一步：框选完整姓名牌，包含姓名文字和背景颜色','module');layout.addWidget(self.prompt)
        self.view=CaptureView(image);layout.addWidget(self.view,1)
        self.polygon=PolygonView();layout.addWidget(self.polygon,1);self.polygon.hide()
        self.feature_controls=QHBoxLayout()
        self.zoom=QComboBox();self.zoom.addItems(['2 倍','4 倍','6 倍','8 倍']);self.zoom.setCurrentIndex(1)
        self.zoom.currentIndexChanged.connect(lambda i:self.polygon.set_zoom((2,4,6,8)[i]))
        self.direction=QComboBox();self.direction.addItems(['请选择截图中的朝向','朝左','朝右'])
        self.direction.currentIndexChanged.connect(self.feature_changed)
        self.undo=button('撤销顶点',self.polygon.undo);self.clear=button('清空多边形',self.polygon.clear_points)
        for widget in (self.zoom,self.direction,self.undo,self.clear):self.feature_controls.addWidget(widget);widget.hide()
        layout.addLayout(self.feature_controls);self.polygon.changed.connect(self.feature_changed)
        self.message=label('使用同一张原始游戏截图；保存后重启生效。','muted');layout.addWidget(self.message)
        row=QHBoxLayout();row.addWidget(button('重新选择',self.reset));row.addStretch()
        self.buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存角色模板')
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.buttons.accepted.connect(self.save);self.buttons.rejected.connect(self.reject);row.addWidget(self.buttons);layout.addLayout(row)
        self.view.selected.connect(self.selected)
        # Include the full-size screenshot plus the instructions and action row.
        layout.activate();self.resize(self.sizeHint())
    def reset(self):
        self.boxes=[];self.feet=None;self.view.point_mode=False
        self.view.show();self.polygon.hide();self.polygon.clear_points();self.direction.setCurrentIndex(0)
        for widget in (self.zoom,self.direction,self.undo,self.clear):widget.hide()
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.prompt.setText('第一步：框选完整姓名牌，包含姓名文字和背景颜色')
    STEPS=('第二步：拖动框选称号/勋章文字区域',
           '第三步：拖动框选整个人物（从帽子顶到名牌下沿），名牌被遮挡时用于识别',
           '第四步：点击人物脚底中心，记录名牌到脚底的偏移')
    def selected(self,value):
        if len(self.boxes)<3:
            if min(value[2:])<2:self.message.setText('区域过小，请重新框选');return
            if len(self.boxes)==2:
                x,y,w,h=value;nx,ny,nw,nh=self.boxes[0]
                if not (x<=nx and nx+nw<=x+w and y<ny and ny+nh<=y+h):
                    self.message.setText('整身框需包含名牌，并从名牌上方的帽子开始');return
            self.boxes.append(value)
            self.prompt.setText(self.STEPS[len(self.boxes)-1])
            self.view.point_mode=len(self.boxes)==3
        else:
            x,y,w,h=self.boxes[2]
            if not (x<=value[0]<x+w and y<=value[1]<y+h):
                self.message.setText('脚底中心必须在刚刚选择的全身框内');return
            self.feet=value
            x,y,w,h=self.boxes[2];self.polygon.set_image(self.image[y:y+h,x:x+w].copy())
            self.zoom.setCurrentIndex(1);self.view.hide();self.polygon.show()
            for widget in (self.zoom,self.direction,self.undo,self.clear):widget.show()
            self.prompt.setText('第五步：在放大全身图上点击顶点圈出帽子，再选择截图中的朝向')
            self.message.setText('至少三个顶点；末点自动连回起点。右键撤销；只圈帽子，避开背景、特效和其他人物。')
            self.feature_changed()
    def feature_changed(self,*args):
        valid=False
        if len(self.boxes)==3 and self.feet is not None and self.direction.currentIndex()>0:
            from src.player.templates import polygon_mask
            try:
                polygon_mask(self.polygon.points,self.boxes[2][2],self.boxes[2][3]);valid=True
            except ValueError:pass
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(valid)
    def save(self):
        try:
            nametag,medal,body=self.boxes
            if not self.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled():
                raise ValueError('请完成帽子多边形和朝向选择')
            self.profiles.capture(self.name,self.image,nametag,medal,feet=self.feet,body=body,
                                  feature_polygon=self.polygon.points,
                                  feature_facing=('left' if self.direction.currentIndex()==1 else 'right'))
            self.accept()
        except (OSError,ValueError) as exc:self.message.setText('保存失败：'+str(exc))
