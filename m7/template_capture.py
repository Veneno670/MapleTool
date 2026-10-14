"""Select nameplate, medal, full body and feet from one explicitly connected raw game frame."""
from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QImage,QPixmap,QPen
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QGraphicsView,QGraphicsScene,QDialogButtonBox
from m7.workspace_widgets import label,button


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


class TemplateCapture(QDialog):
    def __init__(self,parent,profiles,name,image):
        super().__init__(parent);self.setWindowTitle('截取角色模板 · '+name)
        self.profiles,self.name=profiles,name;self.image=image;self.boxes=[];self.feet=None
        layout=QVBoxLayout(self);self.prompt=label('第一步：拖动框选角色名牌（只包含名称文字区域）','module');layout.addWidget(self.prompt)
        self.view=CaptureView(image);layout.addWidget(self.view,1)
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
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.prompt.setText('第一步：拖动框选角色名牌（只包含名称文字区域）')
    STEPS=('第二步：拖动框选称号/勋章文字区域',
           '第三步：拖动框选整个人物（从帽子顶到名牌下沿），名牌被遮挡时用于识别',
           '第四步：点击人物脚底中心，记录名牌到脚底的偏移')
    def selected(self,value):
        if len(self.boxes)<3:
            if min(value[2:])<2:self.message.setText('区域过小，请重新框选');return
            if len(self.boxes)==2:
                x,y,w,h=value;nx,ny,nw,nh=self.boxes[0]
                if not (x<=nx and nx+nw<=x+w and y<ny):
                    self.message.setText('整身框需包含名牌，并从名牌上方的帽子开始');return
            self.boxes.append(value)
            self.prompt.setText(self.STEPS[len(self.boxes)-1])
            self.view.point_mode=len(self.boxes)==3
        else:
            self.feet=value;self.prompt.setText('名牌、称号、整身和脚底位置已选择，可保存或重新选择')
            self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(True)
    def save(self):
        try:
            nametag,medal,body=self.boxes
            self.profiles.capture(self.name,self.image,nametag,medal,feet=self.feet,body=body)
            self.accept()
        except (OSError,ValueError) as exc:self.message.setText('保存失败：'+str(exc))
