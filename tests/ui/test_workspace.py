import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox
from src.ui.workspace.window import WorkspaceWindow
from src.ui.workspace.settings import WorkspaceSettings, read_startup
from src.ui.workspace.records import WorkspaceTools, WorkspaceDiagnostics, beijing
from src.ui.contracts import UiEvent


def test_navigation_and_disconnected_boundary(app, paths, tmp_path):
    w = WorkspaceWindow(paths, root=tmp_path)
    assert (w.width(), w.height()) == (1280, 800)
    assert [w.nav.item(i).text() for i in range(w.nav.count())] == ['总览', '地图路线', '配置', '诊断', '工具记录']
    w.connect_btn.click()
    assert not w.connected and w.frames.currentIndex() == 0
    assert '尚未接入' in w.connection_message.text()
    assert all(not b.isEnabled() for b in (w.allowed, w.start_btn, w.stop_btn, w.disconnect_btn))
    for i in (2, 3, 4, 0):
        w.nav.setCurrentRow(i)
        assert w.pages.currentIndex() == i
    w.tools.open_btn.click()
    assert w.tools.stack.currentIndex() == 1
    assert w.tools.records_table.rowCount() == 0
    w.close()


def test_draft_persistence_and_external_conflict(app, paths, tmp_path):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    production = cfg / 'local.yaml'
    production.write_text('physics: {speed_percent: 121}\n', encoding='utf-8')
    original = production.read_bytes()
    settings = WorkspaceSettings(paths, read_startup(tmp_path))
    assert settings.speed.value() == 121
    settings.character.setCurrentText('林皇测试')
    settings.save()
    assert not settings.dirty
    assert production.read_bytes() == original
    other = WorkspaceSettings(paths, read_startup(tmp_path))
    assert other.character.currentText() == '林皇测试'
    settings.character.setCurrentText('本地修改')
    other.character.setCurrentText('外部修改')
    other.save()
    settings.save()
    assert settings.dirty and '外部修改' in settings.message.text()
    assert json.loads(settings.path.read_text(encoding='utf-8'))['character'] == '外部修改'


def test_dirty_navigation_cancel_and_discard(app, paths, tmp_path, monkeypatch):
    w = WorkspaceWindow(paths, root=tmp_path)
    w.nav.setCurrentRow(2)
    w.settings.character.setCurrentText('未保存')
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Cancel)
    w.nav.setCurrentRow(3)
    assert w.nav.currentRow() == w.pages.currentIndex() == 2
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Discard)
    w.nav.setCurrentRow(3)
    assert w.pages.currentIndex() == 3 and not w.settings.dirty
    w.close()


def test_invalid_yaml_does_not_abort_window(app, paths, tmp_path):
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/local.yaml').write_text('bad: [', encoding='utf-8')
    w = WorkspaceWindow(paths, root=tmp_path)
    assert '配置读取失败' in w.connection_message.text()
    w.close()


def test_beijing_filter_and_export(app, paths, monkeypatch):
    import src.ui.workspace.records as records
    data = [dict(started_at='2026-10-13T17:00:00Z', ended_at='2026-10-13T17:00:08Z',
        character='林皇', kind='测谎事件', events=[dict(timestamp='2026-10-13T17:00:01Z', message='触发')]),
        dict(started_at='2026-10-13T15:00:00Z', kind='瞬时误触发')]
    w = WorkspaceTools(paths, lambda: data)
    assert beijing(data[0]['started_at']).startswith('2026-10-14T01:00:00')
    assert beijing('01:00:00') == beijing('2026-10-14T01:00:00') == '未知'
    w.date.setCurrentText('2026-10-14')
    assert w.records_table.rowCount() == 1
    w.records_table.selectRow(0)
    assert w.details.text() == '角色：林皇'
    exports = []
    monkeypatch.setattr(records, 'export_json', lambda parent, value, default: exports.append(value))
    w.export()
    assert exports[0]['records'][0]['events'][0]['timestamp'].endswith('+08:00')
    w.search.setText('不存在')
    assert not w.export_btn.isEnabled()


def test_diagnostics_log_redraw_is_deferred_and_throttled(app, paths):
    """整表重画占着解释器锁、会拖慢识别线程：页面没显示时不画，显示时限频。"""
    w = WorkspaceDiagnostics(paths)
    w.accept_events([UiEvent(1791900000+i, 'combat', {'message': str(i)}) for i in range(5)])
    assert len(w.history) == 5 and w.log.rowCount() == 0     # 没显示：只记历史
    w.show(); app.processEvents()
    try:
        assert w.log.rowCount() == 5                         # 切到本页时补画
        assert w.log.item(4, 3).toolTip() == '4'
        w.RENDER_INTERVAL_S = 60.
        w.accept_events([UiEvent(1791900010, 'combat', {'message': '新'})])
        assert w.log.rowCount() == 5 and w._render_timer.isActive()   # 刚画过：排队，不立刻重画
        w._flush()
        assert w.log.rowCount() == 6
    finally:
        w.close()


def test_diagnostics_filters_and_history_bound(app, paths):
    w = WorkspaceDiagnostics(paths)
    w.accept_events([UiEvent(1791900000, 'capture', {'message': str(i), 'level': 'INFO'}) for i in range(2002)])
    assert len(w.history) == 2000 and w.evicted == 2 and w.dropped == 0
    w.accept_events([UiEvent(1791900000, 'perception', {'message': '识别失败', 'level': 'WARNING'})])
    w.level.setCurrentText('WARN')
    assert w.log.rowCount() == 1
    w.search.setText('无此日志')
    assert w.log.rowCount() == 0
    assert w.performance.item(0,1).text() == '—'
    w.clear()
    assert not w.history


def test_embedded_editor_cannot_launch_game(app, paths):
    from src.ui.render.editor import RenderEditor
    w = RenderEditor(paths, embedded=True)
    assert w.start_btn.isHidden()
    w.start_patrol()
    assert '总览' in w.status.text()
    w.close()

def test_selected_route_presentation_keeps_planning_and_save(app, paths):
    import time
    from pathlib import Path
    from src.ui.workspace.routes import WorkspaceRouteEditor
    map_path = Path(__file__).resolve().parents[2] / 'data/maps/103010000/map.json'
    w = WorkspaceRouteEditor(paths, map_path)
    try:
        w.show()
        for pid in (39,50,38):w.pick(pid)
        assert w.ids() == [39,50,38]
        assert w.selection.itemWidget(w.selection.item(0)) is not None
        w.remove_platform(50)
        assert w.ids() == [39,38]
        w.pick(50)
        # InternalMove and explicit item movement share the stored Qt item order.
        item=w.selection.takeItem(2); w.selection.insertItem(1,item); w.invalidate()
        assert w.ids() == [39,50,38]
        w.generate_route()
        deadline=time.monotonic()+8
        while w.future and time.monotonic()<deadline:
            app.processEvents(); time.sleep(.01)
        assert w.plan and w.plan.closed and w.save_btn.isEnabled()
        assert w.direction.text() == 'P39 → P50 → P38 → P39'
        w.actions_fold.click()
        assert w.actions.isVisible()
        w.name.setText('界面回归测试')
        assert w.plan is None
        w.generate_route()
        deadline=time.monotonic()+8
        while w.future and time.monotonic()<deadline:
            app.processEvents(); time.sleep(.01)
        w.save()
        assert w.store.load('103010000','界面回归测试')['name'] == '界面回归测试'
    finally:w.close()


def test_switch_thumb_and_keyboard(app, paths):
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QPoint
    from src.ui.workspace.settings import WorkspaceSettings
    w=WorkspaceSettings(paths,{})
    w.show(); app.processEvents()
    original=w.enabled.isChecked()
    QTest.mouseClick(w.enabled,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,QPoint(36,14))
    assert w.enabled.isChecked() != original
    assert w.solve.isEnabled() == w.enabled.isChecked()
    w.enabled.setFocus(); QTest.keyClick(w.enabled,Qt.Key.Key_Space)
    assert w.enabled.isChecked() == original
    w.discard(); w.close()


def test_reference_viewport_does_not_scroll_due_to_hidden_pages(app, paths, tmp_path):
    w=WorkspaceWindow(paths,root=tmp_path)
    w.show(); w.resize(1280,800)
    try:
        for index in (0,2,3,4,0):
            w.nav.setCurrentRow(index); app.processEvents()
            assert w.content_scroll.transform().m11() == pytest.approx(1)
            assert w.content_scroll.horizontalScrollBar().maximum()==0
            assert w.content_scroll.verticalScrollBar().maximum()==0
        w.nav.setCurrentRow(3)
        w.accept_events([UiEvent(1791959528+i, '感知', {'message':'长日志内容' * 50}) for i in range(40)])
        app.processEvents()
        assert w.diagnostics.log.horizontalScrollBar().maximum() == 0
        assert w.diagnostics.log.item(0,3).toolTip() == '长日志内容' * 50
        w.resize(1100,700); app.processEvents()
        from PySide6.QtCore import Qt, QSize
        assert w.size() == w.minimumSize() == w.maximumSize() == QSize(1280,800)
        assert not w.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
        assert w.content_scroll.transform().m11() == pytest.approx(1)
        assert w.content_scroll.horizontalScrollBar().maximum()==0
        assert w.content_scroll.verticalScrollBar().maximum()==0
        # The live widget canvas scales to retain every persistent control.
        rect=w.content_scroll.mapFromScene(w.content_scroll.proxy.sceneBoundingRect()).boundingRect()
        assert rect.width()<=w.content_scroll.viewport().width()+1
        assert rect.height()<=w.content_scroll.viewport().height()+1
    finally:w.close()


def test_fractional_resume_delay_is_not_rounded_by_presentation(app,paths):
    w=WorkspaceSettings(paths,{'anticheat':{'resume_delay_s':2.75}})
    assert w.delay.value()==2.75
    w.character.setCurrentText('保留小数'); w.save()
    assert json.loads(w.path.read_text(encoding='utf-8'))['delay']==2.75
    w.close()


def test_scaled_native_viewport_routes_mouse_and_popups(app,paths,tmp_path):
    from PySide6.QtCore import Qt,QPointF
    from PySide6.QtTest import QTest
    w=WorkspaceWindow(paths,root=tmp_path)
    w.show(); w.resize(1100,700)
    def click(widget):
        local=widget.mapTo(w.pages,widget.rect().center())
        point=w.content_scroll.mapFromScene(QPointF(local))
        QTest.mouseClick(w.content_scroll.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,point)
        app.processEvents()
    try:
        w.nav.setCurrentRow(4); app.processEvents()
        click(w.tools.open_btn)
        assert w.tools.stack.currentIndex()==1
        before=w.settings.enabled.isChecked(); click(w.settings.enabled)
        assert w.settings.enabled.isChecked()!=before
        w.settings.discard()
        w.nav.setCurrentRow(2); app.processEvents()
        click(w.settings.job)
        assert w.settings.job.view().isVisible()
        w.settings.job.hidePopup(); w.settings.discard()
    finally:w.close()


def _snapshot(self_state, stale=False):
    return SimpleNamespace(perception={'self': self_state, 'stale': stale}, frame=None, timestamp=1.,
                           system={'map_id': '200000000'}, combat={'state': 'stopped'})


def test_overview_shows_self_tracking_status_with_fixed_width(app, paths, tmp_path):
    w = WorkspaceWindow(paths, root=tmp_path)
    w.show()
    field = w.status_fields['self']
    assert field.text() == '人物：—'
    states = [
        ({'identity': 'locked', 'position': 'visual', 'evidence': 'strong', 'reason': 'tracked_strong'}, '人物：直接看见'),
        ({'identity': 'locked', 'position': 'visual', 'evidence': 'weak', 'reason': 'tracked_weak'}, '人物：看见（弱）'),
        ({'identity': 'ambiguous', 'position': 'estimated', 'evidence': 'none', 'error_screen': [11.4, 11.],
          'reason': 'ambiguous_overlap'}, '人物：估计 ±11px'),
        ({'identity': 'unknown', 'position': 'unusable', 'evidence': 'none', 'reason': 'no_strong_evidence'}, '人物：未识别'),
        ({'identity': 'locked', 'position': 'unusable', 'evidence': 'none', 'reason': 'scene_unmeasured'}, '人物：位置不可用'),
        ({'identity': 'unknown', 'position': 'unusable', 'evidence': 'none', 'reason': 'templates_missing'}, '人物：缺少模板'),
    ]
    widths = set()
    for state, text in states:
        w.set_frame_source(True, _snapshot(state), update_preview=False)
        assert field.text() == text
        widths.add(field.width())
        assert field.fontMetrics().horizontalAdvance(field.text()) <= field.width()
    assert len(widths) == 1                      # 文字变化时宽度不变，状态栏不跳动
    w.set_frame_source(True, _snapshot(states[2][0]), update_preview=False)
    assert '暂时分不清' in field.toolTip() and '±11px' in field.toolTip()
    w.set_frame_source(True, _snapshot(states[0][0], stale=True), update_preview=False)
    assert field.text() == '人物：—'
    w.set_frame_source(False)
    assert field.text() == '人物：—'
    w.close()


def test_lie_detector_settings_live_in_tools_module(app, paths, tmp_path, monkeypatch):
    record = dict(started_at='2026-10-14T15:00:00Z', kind='测谎事件', character='林皇',
                  events=[dict(timestamp='2026-10-14T15:00:01Z', message='触发测谎')])
    w = WorkspaceWindow(paths, root=tmp_path, record_provider=lambda: [record])
    w.show()
    try:
        s, tools = w.settings, w.tools
        # 测谎开关不在配置页，而是作为测谎识别模块的「测谎设置」页
        assert not s.isAncestorOf(s.enabled) and tools.isAncestorOf(s.enabled)
        assert s.isAncestorOf(s.focus_auto_return)
        w.nav.setCurrentRow(4); tools.open_btn.click()
        assert tools.sections.currentWidget() is s.lie_panel
        tools.tab_buttons['识别记录'].click()
        assert tools.records_table.isVisible() and tools.records_table.rowCount() == 1
        tools.records_table.selectRow(0)
        assert not hasattr(tools, 'raw_btn') and tools.video_btn.isVisible()
        texts = [l.text() for l in tools.detail_body.findChildren(type(tools.details)) if l.isVisible()]
        assert not any(t in ('事件过程', '证据材料') or '游戏结果' in t for t in texts)
        tools.tab_buttons['测谎设置'].click()
        # 两页分别保存：保存测谎设置不带走配置页未保存的修改
        s.character.setCurrentText('配置未保存')
        before = s.delay.value(); s.delay.setValue(before + 1)
        assert s.section_dirty('lie') and s.section_dirty('config')
        s.lie_save_btn.click()
        saved = json.loads(s.path.read_text(encoding='utf-8'))
        assert saved['delay'] == before + 1 and saved['character'] != '配置未保存'
        assert not s.section_dirty('lie') and s.section_dirty('config')
        s.discard('config')
        assert not s.dirty
        # 离开工具记录页时同样提示未保存
        s.resume.setChecked(not s.resume.isChecked())
        monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Cancel)
        w.nav.setCurrentRow(0)
        assert w.nav.currentRow() == w.pages.currentIndex() == 4
        s.lie_discard_btn.click()
        assert not s.dirty
    finally:
        w.close()


def test_overview_can_hide_live_frames(app, paths, tmp_path):
    w = WorkspaceWindow(paths, root=tmp_path)
    w.show()
    try:
        assert w.frames.isVisible() and not w.hidden_frames.isVisible()
        w.hide_frames.setChecked(True)
        assert not w.frames.isVisible() and w.hidden_frames.isVisible() and not w.overlay.isEnabled()
        w.hide_frames.setChecked(False)
        assert w.frames.isVisible() and not w.hidden_frames.isVisible() and w.overlay.isEnabled()
    finally:
        w.close()
