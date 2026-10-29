"""Read-only diagnostics and extensible tool library for the native workspace."""
from collections import deque
from datetime import datetime, timezone, timedelta
import json
import math
from pathlib import Path
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QLineEdit,
    QCheckBox, QTableWidgetItem, QStackedWidget, QFileDialog, QPlainTextEdit, QDialog, QScrollArea, QHeaderView, QGridLayout, QFrame)
from src.ui.workspace.widgets import surface, button, table, ToolCard
from src.ui.workspace.widgets import label, heading, divider, Switch
from src.ui.icons import icon

BEIJING = timezone(timedelta(hours=8), 'Asia/Shanghai')


def beijing(value):
    try:
        if isinstance(value, str):
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if dt.tzinfo is None: return '未知'
        elif type(value) in (int, float) and math.isfinite(value):
            dt = datetime.fromtimestamp(value, timezone.utc)
        else: return '未知'
        return dt.astimezone(BEIJING).isoformat(timespec='milliseconds')
    except (ValueError, OverflowError, OSError):
        return '未知'


def fill(t, rows):
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row): t.setItem(r, c, QTableWidgetItem(str(value)))


def export_json(parent, data, default):
    path, _ = QFileDialog.getSaveFileName(parent, '导出记录', str(default), 'JSON (*.json)')
    if not path: return False
    source=getattr(parent,'record_source',None)
    if source and Path(path).resolve()==Path(source).resolve():raise ValueError('导出文件不能覆盖测谎记录源，请选择其他文件名')
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return True


class WorkspaceDiagnostics(QWidget):
    def __init__(self, paths, *, log_directory=None):
        super().__init__()
        self.paths = paths
        self.log_directory=Path(log_directory) if log_directory is not None else paths.logs_dir
        self.history = deque(maxlen=2000)
        self.evicted = self.dropped = 0
        self.setStyleSheet('QLabel#section {font-size:18px;} QHeaderView::section {font-size:13px;}')
        outer=QVBoxLayout(self); outer.setContentsMargins(0,0,0,0); outer.setSpacing(16)
        outer.addLayout(heading('运行诊断','监控脚本运行状态，查看运行日志与模块性能指标，帮助定位问题'))
        body=QHBoxLayout(); body.setSpacing(12)
        left,ll=surface(); right,rl=surface(); ll.setSpacing(8); rl.setSpacing(10)
        ll.addWidget(label('运行日志','section'))
        row=QHBoxLayout(); row.setSpacing(10)
        self.level=QComboBox(); self.level.addItems(['全部级别','INFO','WARN','ERROR'])
        self.module=QComboBox(); self.module.addItem('全部模块')
        self.search=QLineEdit(); self.search.setPlaceholderText('搜索日志关键词…')
        row.addWidget(self.level,1); row.addWidget(self.module,1); row.addWidget(self.search,2); ll.addLayout(row)
        row=QHBoxLayout(); self.follow=QCheckBox('自动滚动'); self.follow.setChecked(True); row.addWidget(self.follow)
        self.pause_btn=button('暂停滚动',lambda:self.follow.setChecked(not self.follow.isChecked()),'player-pause')
        self.follow.toggled.connect(lambda v:self.pause_btn.setText('暂停滚动' if v else '恢复滚动'))
        row.addWidget(self.pause_btn); row.addWidget(button('清空显示',self.clear,'trash')); row.addStretch(); ll.addLayout(row)
        self.log=table(['时间','级别','模块','内容']); self.log.setWordWrap(False)
        self.log.verticalHeader().setDefaultSectionSize(28)
        self.log.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        for i,width in enumerate((78,86,66)):
            self.log.horizontalHeader().setSectionResizeMode(i,QHeaderView.ResizeMode.Fixed); self.log.setColumnWidth(i,width)
        self.log.horizontalHeader().setStretchLastSection(False)
        self.log.horizontalHeader().setSectionResizeMode(3,QHeaderView.ResizeMode.Stretch); ll.addWidget(self.log,1)
        row=QHBoxLayout(); self.count=label('显示 0 条 / 上限 2000 · 历史淘汰 0 条 · 输入丢弃 0 条','muted'); row.addWidget(self.count,1)
        row.addWidget(button('导出日志',self.export,'download')); row.addWidget(button('打开日志目录',self.open_directory,'folder-open')); ll.addLayout(row)
        path_row=button('日志文件位置　'+str(self.log_directory),self.open_directory,'folder-open'); path_row.setStyleSheet('text-align:left;font-size:12px;background:#08212f;'); ll.addWidget(path_row)
        row=QHBoxLayout(); row.addWidget(label('链路性能','section'),1); units=label('未采集显示 —（单位：ms）','muted'); units.setWordWrap(False); row.addWidget(units); rl.addLayout(row)
        self.performance=table(['阶段','最近','近60秒均值','近60秒P95']); self.performance.setFixedHeight(298)
        self.performance.horizontalHeader().setFixedHeight(32)
        self.performance.verticalHeader().setDefaultSectionSize(38)
        self.performance.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.performance.setStyleSheet('QTableWidget {font-size:14px;background:transparent;border:0;}'); self.performance.setShowGrid(True)
        self.performance.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self.phase_names=['小地图黄点识别','小地图定位总耗时','人物识别','怪物识别','跟踪与攻击范围','感知总耗时','战斗决策']
        fill(self.performance,[(n,'—','—','—') for n in self.phase_names])
        from PySide6.QtGui import QColor
        for r in (0,3):
            for c in (0,1):
                item=self.performance.item(r,c); item.setForeground(QColor('#43e5ce'))
                font=item.font(); font.setPixelSize(14 if c==0 else 16); font.setBold(True); item.setFont(font)
        rl.addWidget(self.performance)
        rl.addWidget(label('各阶段独立统计，不累加为端到端耗时。','muted')); rl.addWidget(divider())
        status_title=label('运行状态','section'); status_title.setStyleSheet('font-size:16px;'); rl.addWidget(status_title)
        metrics_layout=QVBoxLayout(); metrics_layout.setSpacing(12); first_metrics=QHBoxLayout(); second_metrics=QHBoxLayout(); self.metrics={}
        for i,(key,title,unit) in enumerate([('capture','捕获帧率','FPS'),('locate','定位帧率','FPS'),('perception','感知帧率','FPS'),('peak','决策峰值耗时','ms'),('age','当前帧龄','ms')]):
            block=QWidget(); col=QVBoxLayout(block); col.setContentsMargins(12,4,4,4); col.setSpacing(8); col.addWidget(label(title,'muted')); value=label('— '+unit,'value'); value.setStyleSheet('font-size:20px;font-weight:600;'); col.addWidget(value); self.metrics[key]=value
            row=first_metrics if i<3 else second_metrics; row.addWidget(block,1)
            if i in (0,1,3):
                separator=QFrame(); separator.setFixedSize(1,54); separator.setStyleSheet('background:#244959;'); row.addWidget(separator)
        metrics_layout.addLayout(first_metrics); metrics_layout.addWidget(divider()); metrics_layout.addLayout(second_metrics)
        rl.addLayout(metrics_layout); rl.addWidget(divider())
        self.runtime=label('未采集的指标显示 —','muted'); rl.addWidget(self.runtime); rl.addStretch()
        body.addWidget(left,5); body.addWidget(right,3); outer.addLayout(body,1)
        for w in (self.level,self.module): w.currentTextChanged.connect(self.render)
        self.search.textChanged.connect(self.render)

    def accept_events(self, events):
        for e in events:
            if len(self.history)==self.history.maxlen: self.evicted += 1
            self.history.append(e)
            if self.module.findText(e.kind)<0: self.module.addItem(e.kind)
        self.render()

    def selected(self):
        result=[]
        query=self.search.text().casefold()
        for e in self.history:
            level=str(e.payload.get('level','INFO')).upper()
            if level=='WARNING': level='WARN'
            message=str(e.payload.get('message',e.payload.get('state',e.kind)))
            if self.level.currentIndex() and level!=self.level.currentText(): continue
            if self.module.currentIndex() and e.kind!=self.module.currentText(): continue
            if query and query not in (message+' '+e.kind).casefold(): continue
            result.append((e,level,message))
        return result

    def render(self,*_):
        pos=self.log.verticalScrollBar().value()
        fill(self.log,[(beijing(e.timestamp)[11:19] if beijing(e.timestamp)!='未知' else '未知',level,e.kind,message) for e,level,message in self.selected()])
        from PySide6.QtGui import QColor
        for r,(_,level,_) in enumerate(self.selected()):
            for c in range(self.log.columnCount()):
                self.log.item(r,c).setToolTip(self.log.item(r,c).text())
            self.log.item(r,1).setForeground(QColor({'WARN':'#f6bf44','ERROR':'#fa6e81'}.get(level,'#43dfc5')))
            self.log.item(r,1).setIcon(icon('circle-filled',color={'WARN':'#f6bf44','ERROR':'#fa6e81'}.get(level,'#43dfc5'),size=12))
        if self.follow.isChecked(): self.log.scrollToBottom()
        else: self.log.verticalScrollBar().setValue(pos)
        self.count.setText(f'显示 {self.log.rowCount()} 条 / 上限 2000 · 历史淘汰 {self.evicted} 条 · 输入丢弃 {self.dropped} 条')

    def clear(self):
        self.history.clear(); self.render()

    def set_snapshot(self,s):
        def value(v):return '—' if v is None else str(v)
        timings=s.system.get('timings',{})
        for row,key in enumerate(('minimap_dot','localization','player','mobs','tracking_attack','perception','combat')):
            for column,field in enumerate(('latest','mean','p95'),1):
                self.performance.item(row,column).setText(value(timings.get(key,{}).get(field)))
        # Only existing public fields are displayed; rolling stats are not fabricated.
        self.performance.item(5,1).setText(value(s.perception.get('processing_ms')))
        self.performance.item(6,1).setText(value(s.combat.get('last_tick_ms')))
        self.metrics['capture'].setText(value(s.system.get('capture_fps'))+' FPS')
        self.metrics['perception'].setText(value(s.perception.get('fps'))+' FPS')
        self.metrics['peak'].setText(value(s.combat.get('max_tick_ms'))+' ms')
        self.metrics['locate'].setText(value(s.system.get('vision_fps'))+' FPS')
        age=s.perception.get('age_s')
        self.metrics['age'].setText((str(round(age*1000,1)) if isinstance(age,(int,float)) else '—')+' ms')
        self.dropped=s.system.get('adapter',{}).get('dropped_events',0)
        self.runtime.setText('事件文件：'+str(s.combat.get('event_log') or '尚未启动巡逻'))

    def export(self):
        try:
            export_json(self,[dict(timestamp=beijing(e.timestamp),kind=e.kind,payload=e.payload) for e,_,_ in self.selected()],self.paths.logs_dir/'events.json')
        except (OSError,ValueError) as exc: self.count.setText('导出失败：'+str(exc))

    def open_directory(self):
        self.log_directory.mkdir(parents=True,exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.log_directory)))


class WorkspaceTools(QWidget):
    """Record provider is injected; this UI never infers sessions from incomplete logs."""
    def __init__(self, paths, provider=None):
        super().__init__()
        self.paths, self.provider = paths, provider
        self.record_source=paths.logs_dir/'lie-detector-records.json'
        self.records=[]; self.visible_records=[]
        outer=QVBoxLayout(self); outer.setContentsMargins(0,0,0,0)
        self.stack=QStackedWidget(); outer.addWidget(self.stack)
        home=QWidget(); hl=QVBoxLayout(home); hl.setContentsMargins(10,10,0,0); hl.setSpacing(18)
        home.setStyleSheet('QLabel#title {font-size:20px;} QLabel#section {font-size:18px;} QLabel#muted {font-size:12px;}')
        hl.addWidget(label('工具记录','title')); hl.addWidget(label('选择工具，查看对应的运行记录。','muted'))
        card,cl=surface(ToolCard); card.activated.connect(self.open_records); card.setFixedSize(510,200); cl.setContentsMargins(28,28,20,20)
        tool_icon=QWidget(); tool_icon.setFixedSize(96,80)
        clipboard=label(''); clipboard.setParent(tool_icon); clipboard.setPixmap(icon('clipboard-text',color='#00e1ce',size=80).pixmap(80,80)); clipboard.setGeometry(0,0,80,80)
        clock=label(''); clock.setParent(tool_icon); clock.setPixmap(icon('clock',color='#00e1ce',size=38).pixmap(38,38)); clock.setGeometry(36,38,38,38); clock.setStyleSheet('background:#052535;')
        tool_row=QHBoxLayout(); tool_row.addWidget(tool_icon); tool_text=QVBoxLayout(); tool_text.setSpacing(8)
        tool_text.addWidget(label('测谎识别记录','section'))
        tool_text.addWidget(label('查看测谎触发、处理过程与巡逻恢复记录。','muted'))
        tool_row.addLayout(tool_text,1); cl.addLayout(tool_row); cl.addStretch()
        cl.addSpacing(20); row=QHBoxLayout(); row.addWidget(label('北京时间（UTC+8）','muted'),1)
        self.open_btn=button('打开工具',self.open_records,'arrow-right'); self.open_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft); self.open_btn.setMinimumWidth(156); self.open_btn.setObjectName('outline'); row.addWidget(self.open_btn); cl.addLayout(row)
        hl.addWidget(card)
        chat_card, chat_layout = surface(ToolCard)
        chat_card.setFixedSize(510, 160)
        chat_layout.addWidget(label('聊天监控', 'section'))
        chat_layout.addWidget(label('框选屏幕区域，只识别白色文字，实时显示并自动保存。', 'muted'))
        chat_layout.addWidget(button('打开工具', self.open_chat, 'arrow-right'))
        chat_card.activated.connect(self.open_chat)
        hl.addWidget(chat_card); hl.addStretch(); self.stack.addWidget(home)
        detail=QWidget(); dl=QVBoxLayout(detail); dl.setContentsMargins(0,0,0,0); dl.setSpacing(16)
        row=heading('测谎识别记录','查看触发过程与巡逻恢复情况')
        row.addWidget(button('返回工具记录',lambda:self.stack.setCurrentIndex(0))); dl.addLayout(row)
        body=QHBoxLayout(); body.setSpacing(14)
        left=QWidget(); ll=QVBoxLayout(left); ll.setContentsMargins(0,0,0,0); ll.setSpacing(14)
        row=QHBoxLayout(); self.date=QComboBox(); self.date.addItem('全部日期')
        self.kind=QComboBox(); self.kind.addItems(['全部类型','测谎事件','瞬时误触发'])
        self.search=QLineEdit(); self.search.setPlaceholderText('搜索记录关键词…')
        self.date.setFixedWidth(170); self.kind.setFixedWidth(120)
        for field in (self.date,self.kind,self.search):field.setStyleSheet('min-height:24px;')
        refresh_btn=button('刷新',self.refresh,'refresh'); refresh_btn.setStyleSheet('min-height:24px;'); refresh_btn.setFixedWidth(90)
        row.addWidget(self.date); row.addWidget(self.kind); row.addWidget(self.search,1); row.addWidget(refresh_btn); ll.addLayout(row)
        self.message=label('北京时间（UTC+8） · 记录数据源待接入','muted'); self.message.setMinimumHeight(26); ll.addWidget(self.message)
        box,bl=surface(); bl.setContentsMargins(0,0,0,12)
        self.records_table=table(['触发时间（北京时间）','类型','持续时长','巡逻恢复'])
        self.records_table.horizontalHeader().setFixedHeight(38)
        self.records_table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        for i,width in enumerate((230,140,105)):
            self.records_table.horizontalHeader().setSectionResizeMode(i,QHeaderView.ResizeMode.Fixed); self.records_table.setColumnWidth(i,width)
        self.records_table.horizontalHeader().setStretchLastSection(True)
        self.records_table.verticalHeader().setDefaultSectionSize(42)
        bl.addWidget(self.records_table,1)
        bl.addWidget(divider()); footer=QHBoxLayout(); footer.setContentsMargins(14,0,14,0)
        self.record_count=label('共 0 条','muted'); footer.addWidget(self.record_count,1)
        self.export_btn=button('导出筛选记录',self.export,'download'); footer.addWidget(self.export_btn)
        footer.addWidget(button('打开记录目录',self.open_directory,'folder-open')); bl.addLayout(footer)
        note=label('时间按北京时间（UTC+8）展示和导出。','muted'); bl.addWidget(note); ll.addWidget(box,1)
        right,rl=surface(); rl.addWidget(label('记录详情','section')); rl.addWidget(divider())
        self.details=label('选择一条记录查看详情','muted'); self.details.hide()
        self.detail_body=QWidget(); self.detail_body.setStyleSheet('QLabel {font-size:14px;} QLabel#section {font-size:16px;} QLabel#muted {font-size:12px;}')
        self.detail_layout=QVBoxLayout(self.detail_body); self.detail_layout.setContentsMargins(0,0,0,0); self.detail_layout.setSpacing(10)
        details_scroll=QScrollArea(); details_scroll.setWidgetResizable(True); details_scroll.setWidget(self.detail_body); rl.addWidget(details_scroll,1)
        rl.addWidget(divider()); rl.addWidget(label('证据材料','section'))
        row=QHBoxLayout(); row.addWidget(label('截图：未记录','muted'),1)
        self.raw_btn=button('查看原始事件',self.show_raw,'file-text'); self.raw_btn.setEnabled(False); row.addWidget(self.raw_btn); rl.addLayout(row)
        self.video_btn=button('打开测谎录像',self.open_video,'folder-open'); self.video_btn.setEnabled(False)
        rl.addWidget(self.video_btn)
        body.addWidget(left,65); body.addWidget(right,35); dl.addLayout(body,1)
        self.stack.addWidget(detail)
        self.date.currentTextChanged.connect(self.render); self.kind.currentTextChanged.connect(self.render); self.search.textChanged.connect(self.render)
        self.records_table.itemSelectionChanged.connect(self.select)
        self.refresh()

    def open_chat(self):
        if not hasattr(self, 'chat_monitor'):
            from src.ui.chat_monitor_ui import ChatMonitor
            self.chat_monitor = ChatMonitor(self.paths, lambda: self.stack.setCurrentIndex(0))
            self.stack.addWidget(self.chat_monitor)
        else:
            self.chat_monitor.reload()
        self.stack.setCurrentWidget(self.chat_monitor)

    def open_records(self): self.stack.setCurrentIndex(1); self.refresh()

    def refresh(self):
        try:
            self.records=list(self.provider()) if self.provider else []
            self.date.blockSignals(True); selected=self.date.currentText(); self.date.clear(); self.date.addItem('全部日期')
            self.date.addItems(sorted({beijing(r.get('started_at'))[:10] for r in self.records if beijing(r.get('started_at'))!='未知'},reverse=True))
            self.date.setCurrentIndex(max(0,self.date.findText(selected))); self.date.blockSignals(False)
            self.message.setText('北京时间（UTC+8） · '+(f'共 {len(self.records)} 条' if self.provider else '暂无记录 · 持久化记录数据源待接入'))
            self.render()
        except (OSError,ValueError,TypeError) as exc: self.message.setText('读取失败：'+str(exc))

    def render(self,*_):
        selected=self.current()
        selected_key=(selected.get('id') or selected.get('started_at')) if selected else None
        self.visible_records=[]
        for r in self.records:
            if self.date.currentIndex() and not beijing(r.get('started_at')).startswith(self.date.currentText()): continue
            if self.kind.currentIndex() and r.get('kind')!=self.kind.currentText(): continue
            if self.search.text().casefold() not in json.dumps(r,ensure_ascii=False).casefold(): continue
            self.visible_records.append(r)
        self.records_table.blockSignals(True)
        fill(self.records_table,[(beijing(r.get('started_at')).replace('T',' ').removesuffix('+08:00').split('.')[0],r.get('kind','未知'),str(r.get('duration_s') if r.get('duration_s') is not None else '—')+' 秒',r.get('resume','未知')) for r in self.visible_records])
        if selected_key:
            for index,record in enumerate(self.visible_records):
                if (record.get('id') or record.get('started_at'))==selected_key:self.records_table.selectRow(index);break
        self.records_table.blockSignals(False)
        self.record_count.setText(f'共 {len(self.visible_records)} 条')
        from PySide6.QtGui import QColor
        for i,r in enumerate(self.visible_records):
            self.records_table.item(i,1).setForeground(QColor('#43e5cd' if r.get('kind')=='测谎事件' else '#bed0dc'))
            self.records_table.item(i,3).setForeground(QColor('#ff7183' if '失败' in str(r.get('resume','')) else '#43e5cd' if '已恢复' in str(r.get('resume','')) else '#bed0dc'))
        day=datetime.now(BEIJING).date().isoformat()
        today=[r for r in self.records if beijing(r.get('started_at')).startswith(day)]
        self.message.setText(f"今日测谎事件 {sum(r.get('kind')=='测谎事件' for r in today)} 次 · 瞬时误触发 {sum(r.get('kind')=='瞬时误触发' for r in today)} 次（北京时间 UTC+8）" if self.provider else '暂无记录 · 记录数据源待接入（北京时间 UTC+8）')
        self.export_btn.setEnabled(bool(self.visible_records)); self.select()

    def current(self):
        row=self.records_table.currentRow()
        return self.visible_records[row] if 0<=row<len(self.visible_records) else None

    def select(self):
        r=self.current(); self.raw_btn.setEnabled(r is not None)
        video=(r or {}).get('recording',{}).get('video_path')
        self.video_btn.setEnabled(bool(video) and Path(video).is_file())
        self.video_btn.setToolTip(video or '此条记录尚无录像；新功能启用后检测的测谎才会录制')
        while self.detail_layout.count():
            item=self.detail_layout.takeAt(0)
            if item.widget():item.widget().hide(); item.widget().deleteLater()
        if not r:
            self.details.setText('暂无记录' if not self.visible_records else '选择一条记录查看详情')
            self.detail_layout.addWidget(label(self.details.text(),'muted')); self.detail_layout.addStretch(); return
        self.details.setText('游戏结果：未知')
        meta=QWidget(); grid=QGridLayout(meta); grid.setContentsMargins(0,0,0,0); grid.setVerticalSpacing(10)
        for i,(key,title) in enumerate([('character','角色'),('map_id','地图'),('route','路线')]):
            grid.addWidget(label(title,'muted'),i,0); grid.addWidget(label(r.get(key,'未知')),i,1)
        self.detail_layout.addWidget(meta); self.detail_layout.addWidget(divider())
        def display(value):return beijing(value).replace('T',' ').removesuffix('+08:00')
        for title,value in [('触发时间（北京时间）',display(r.get('started_at'))),('结束时间（北京时间）',display(r.get('ended_at')))]:
            block=QWidget(); col=QVBoxLayout(block); col.setContentsMargins(0,0,0,0); col.setSpacing(4); col.addWidget(label(title,'muted')); col.addWidget(label(value)); self.detail_layout.addWidget(block)
        duration_block=QWidget(); duration_row=QHBoxLayout(duration_block); duration_row.setContentsMargins(0,0,0,0); duration_row.addWidget(label('持续时长','muted')); duration_row.addWidget(label(str(r.get('duration_s') if r.get('duration_s') is not None else '—')+' 秒'),1); self.detail_layout.addWidget(duration_block)
        self.detail_layout.addWidget(divider()); self.detail_layout.addWidget(label('事件过程','section'))
        timeline=QWidget(); timeline_layout=QVBoxLayout(timeline); timeline_layout.setContentsMargins(0,0,0,0); timeline_layout.setSpacing(0)
        for event_index,e in enumerate(r.get('events',[])):
            block=QWidget(); block.setFixedHeight(30); row=QHBoxLayout(block); row.setContentsMargins(0,0,0,0); row.setSpacing(10)
            track=QWidget(); track.setFixedWidth(16); track_layout=QVBoxLayout(track); track_layout.setContentsMargins(0,0,0,0); track_layout.setSpacing(0)
            dot=label(''); dot.setPixmap(icon('circle-filled',color='#3de7c8',size=12).pixmap(12,12)); dot.setFixedSize(12,12); track_layout.addWidget(dot)
            if event_index+1<len(r.get('events',[])):
                line=QFrame(); line.setFixedWidth(1); line.setMinimumHeight(18); line.setStyleSheet('background:#36c8b6;'); track_layout.addWidget(line,1,Qt.AlignmentFlag.AlignHCenter)
            row.addWidget(track)
            time_label=label(display(e.get('timestamp')),'muted'); time_label.setWordWrap(False); row.addWidget(time_label); row.addWidget(label(e.get('message','')),1); timeline_layout.addWidget(block)
        self.detail_layout.addWidget(timeline)
        if not r.get('events'):self.detail_layout.addWidget(label('暂无完整事件','muted'))
        self.detail_layout.addWidget(divider()); self.detail_layout.addWidget(label('游戏结果　　未知'))
        self.detail_layout.addWidget(label('结束或恢复巡逻不代表游戏判定通过。','muted')); self.detail_layout.addStretch()

    def open_video(self):
        record=self.current() or {}
        path=record.get('recording',{}).get('video_path')
        if path and Path(path).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))

    def open_directory(self):
        self.paths.logs_dir.mkdir(parents=True,exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.logs_dir)))

    def export(self):
        try:
            rows=[]
            for r in self.visible_records:
                item=dict(r,started_at=beijing(r.get('started_at')),ended_at=beijing(r.get('ended_at')))
                item['events']=[dict(e,timestamp=beijing(e.get('timestamp'))) for e in r.get('events',[])]
                rows.append(item)
            export_json(self,{'timezone':'Asia/Shanghai','records':rows},self.paths.logs_dir/'lie-detector-records-export.json')
        except (OSError,ValueError) as exc:self.message.setText('导出失败：'+str(exc))

    def show_raw(self):
        r=self.current()
        if r is None:return
        # The tools page lives in a scaled QGraphicsProxyWidget. Keep this modal
        # native so Qt cannot embed it into (or clip it against) that canvas.
        dlg=QDialog(self, Qt.WindowType.Dialog | Qt.WindowType.BypassGraphicsProxyWidget)
        dlg.setWindowTitle('原始事件'); dlg.resize(700,500)
        dlg.setStyleSheet('QDialog {background:#071d2c;} QPlainTextEdit {background:#08212f;color:#dce8ef;border:1px solid #36596c;}')
        layout=QVBoxLayout(dlg); view=QPlainTextEdit(); view.setReadOnly(True)
        view.setPlainText(json.dumps(r,ensure_ascii=False,indent=2)); layout.addWidget(view)
        try:dlg.exec()
        finally:dlg.deleteLater()
