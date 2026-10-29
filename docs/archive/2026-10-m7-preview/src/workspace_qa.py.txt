"""Capture the selected workspace designs with isolated screenshot fixtures.

Run from the repository root: python -m src.ui.workspace_qa
No production backend or input controller is instantiated.
"""


def main():
    import os, time
    os.environ['QT_QPA_PLATFORM']='offscreen'
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from src.ui.icons import load_fonts
    from src.ui.paths import PreviewPaths
    from src.ui.workspace import WorkspaceWindow
    from src.ui.contracts import UiEvent
    from PIL import Image, ImageDraw
    app=QApplication([]); load_fonts()
    root=Path.cwd(); out=root/'.runtime/m7/fidelity-rebuild'; out.mkdir(parents=True,exist_ok=True)
    records=[dict(started_at='2026-10-14T06:32:08Z',ended_at='2026-10-14T06:32:26.600Z',kind='测谎事件',duration_s=18.6,resume='已恢复',character='林皇',map_id='103010000',route='工地平台巡逻',events=[dict(timestamp='2026-10-14T06:32:08Z',message='识别到预告'),dict(timestamp='2026-10-14T06:32:11Z',message='小游戏开始'),dict(timestamp='2026-10-14T06:32:26.600Z',message='小游戏结束')])]
    w=WorkspaceWindow(PreviewPaths(out/'state'),map_path=root/'data/maps/103010000/map.json',data_root=root/'data/maps',record_provider=lambda:records)
    records[0]['events'].append(dict(timestamp='2026-10-14T06:32:28.600Z',message='已恢复原路线巡逻'))
    for stamp,kind,duration,resume in [('06:41:22','瞬时误触发',0.6,'原巡逻继续'),('04:18:05','瞬时误触发',0.4,'原巡逻继续'),('03:06:40','测谎事件',21.2,'恢复失败'),('01:25:16','瞬时误触发',0.5,'原巡逻继续')]:
        records.append(dict(started_at='2026-10-14T'+stamp+'Z',kind=kind,duration_s=duration,resume=resume))
    w.show(); w.ensure_editor()
    w.editor.saved_routes.addItem('工地平台巡逻','工地平台巡逻'); w.editor.saved_routes.setCurrentIndex(w.editor.saved_routes.count()-1)
    for pid in [39,50,38]:w.editor.pick(pid)
    w.editor.generate_route()
    end=time.monotonic()+4
    while time.monotonic()<end:app.processEvents();time.sleep(.01)
    w.accept_events([UiEvent(1791959528+i,'感知',{'level':'INFO' if i!=4 else 'WARN','message':msg}) for i,msg in enumerate(['已启动路线：工地平台巡逻','黄点定位有效','检测到 6 只怪物','怪物识别耗时：24.3 ms','帧数据短暂滞后，暂停派发动作','已恢复新鲜帧','开始第 2 圈巡逻','完成第 2 圈，用时 86.3 秒','黄点定位有效','本帧识别 5 只怪物','进入攻击范围：怪物 #3','技能释放完成','本帧识别 4 只怪物','黄点定位有效','前往下一个巡逻点','怪物识别耗时：25.1 ms，识别结果正常'])])
    # Screenshot fixtures only: never populate production telemetry with these values.
    for r,values in enumerate([(1.2,1.4,2.1),(2.5,2.8,4.2),(3.8,4.1,6.0),(24.6,26.3,39.8),(1.3,1.5,2.2),(29.7,31.9,46.8),(5.3,5.8,9.3)]):
        for c,value in enumerate(values,1):w.diagnostics.performance.item(r,c).setText(str(value))
    for key,value in [('capture','30 FPS'),('locate','25 FPS'),('perception','10 FPS'),('peak','72.1 ms'),('age','38 ms')]:w.diagnostics.metrics[key].setText(value)
    for width,height in [(1280,800),(1100,700)]:
        w.resize(width,height)
        for i,name in enumerate(['overview','map-routes','settings','diagnostics','tools']):
            w.nav.setCurrentRow(i); app.processEvents()
            if i==1:w.editor.demo.frame_changed.emit(None); w.editor.canvas.fit(); app.processEvents()
            w.grab().save(str(out/f'{name}-{width}.png'))
        w.tools.open_records(); w.tools.date.setCurrentText('2026-10-14'); w.tools.records_table.selectRow(0); app.processEvents(); w.grab().save(str(out/f'records-{width}.png')); w.tools.stack.setCurrentIndex(0)
    w.close()
    for name,ref in [('overview','overview-disconnected'),('map-routes','map-routes'),('settings','settings'),('diagnostics','diagnostics'),('tools','tools'),('records','lie-detector-records')]:
        reference=Image.open(root/f'docs/m7-design/approved-2026-10-14/{ref}.png').convert('RGB')
        actual=Image.open(out/f'{name}-1280.png').convert('RGB')
        canvas=Image.new('RGB',(reference.width+actual.width,max(reference.height,actual.height)+40),'#ffffff')
        for x,img,title in [(0,reference,'Selected reference: 1487 x 1058'),(reference.width,actual,'Latest requested layout: 1280 x 800; QA fixture data')]:
            canvas.paste(img,(x,40)); ImageDraw.Draw(canvas).text((x+12,12),title,fill='black')
        canvas.save(out/f'{name}-comparison.png')


if __name__ == "__main__":
    main()
