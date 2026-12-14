import yaml

from src.ui.workspace.performance_panel import PerformancePanel

AVAILABLE = {'cpu': (True, ''), 'cuda': (True, 'GeForce GTX 1050'), 'xpu': (False, '没有检测到可用的 Intel 显卡')}


class Store:
    """只实现面板用到的两个接口；保存内容留给断言看。"""
    def __init__(self, data=None, fail=None):
        self.data, self.fail, self.saved = data or {}, fail, []

    def read(self):
        return yaml.safe_dump(self.data).encode('utf-8')

    def save_machine(self, values):
        if self.fail:
            raise ValueError(self.fail)
        self.saved.append(values)
        for path, value in values.items():
            node = self.data
            for part in path[:-1]:
                node = node.setdefault(part, {})
            node[path[-1]] = value


def test_panel_shows_running_choice_and_saves_to_local_config(app):
    store = Store()
    panel = PerformancePanel(store, {'performance': {'tier': 1}, 'anticheat': {'yolo_device': 'auto'}},
                             probe=lambda: AVAILABLE)
    panel.refresh()
    assert panel.group.checkedId() == 1 and panel.device.currentData() == 'auto'
    assert '英伟达' in panel.device_state.text() and 'GTX 1050' in panel.device_state.text()
    panel.radios[4].setChecked(True)
    panel.device.setCurrentIndex(panel.device.findData('cuda'))
    assert '未保存' in panel.status.text() and '可用' in panel.device_state.text()
    panel.save()
    assert panel.accel.currentData() == 'cpu' and '不用显卡' in panel.accel_state.text()
    assert store.saved == [{('performance', 'tier'): 4, ('anticheat', 'yolo_device'): 'cuda',
                            ('perception', 'mobs', 'accelerator'): 'cpu', ('perception', 'mobs', 'backend'): 'template'}]
    assert '重启后生效' in panel.status.text() and '本次启动用的选择：1 档' in panel.status.text()
    # 保存后还没重启就再打开：显示已保存的选择，仍提示运行中的是旧档位
    again = PerformancePanel(store, {'performance': {'tier': 1}}, probe=lambda: AVAILABLE)
    assert again.group.checkedId() == 4 and again.device.currentData() == 'cuda'
    assert '重启后生效' in again.status.text()


def test_panel_warns_about_unavailable_device_and_reports_save_errors(app):
    panel = PerformancePanel(Store(fail='正式配置已被外部修改，请重启后重新编辑'), {}, probe=lambda: AVAILABLE)
    panel.refresh()
    panel.device.setCurrentIndex(panel.device.findData('xpu'))
    assert '不可用' in panel.device_state.text() and '退回自动' in panel.device_state.text()
    panel.save()
    assert '保存失败' in panel.status.text() and '外部修改' in panel.status.text()


def test_mob_accelerator_is_chosen_in_the_panel(app):
    store = Store({'perception': {'mobs': {'accelerator': 'xpu'}}})
    panel = PerformancePanel(store, {'perception': {'mobs': {'accelerator': 'xpu'}}}, probe=lambda: AVAILABLE)
    panel.refresh()
    assert panel.accel.currentData() == 'xpu' and '不可用' in panel.accel_state.text()
    assert '怪物识别加速 Intel' in panel.status.text()
    panel.accel.setCurrentIndex(panel.accel.findData('auto'))
    assert 'GTX 1050' in panel.accel_state.text() and '未保存' in panel.status.text()
    panel.accel.setCurrentIndex(panel.accel.findData('cuda'))
    assert panel.accel_state.text().startswith('可用')
    panel.save()
    assert store.data['perception']['mobs']['accelerator'] == 'cuda'
    assert store.saved[-1][('perception', 'mobs', 'accelerator')] == 'cuda' and '重启后生效' in panel.status.text()


def test_panel_without_store_is_read_only(app):
    panel = PerformancePanel(None, {'performance': {'tier': 3}})
    assert panel.group.checkedId() == 3 and not panel.save_btn.isEnabled()
    assert '不能保存' in panel.status.text()


def test_save_machine_keeps_other_local_settings_and_revision(tmp_path):
    from src.ui.live_config import LiveConfigStore
    (tmp_path/'config').mkdir()
    (tmp_path/'config/local.yaml').write_text(yaml.safe_dump({'input': {'backend': 'esp32'}, 'bot': {'map_id': '1'}}),
                                              encoding='utf-8')
    store = LiveConfigStore(tmp_path)
    store.save_machine({('performance', 'tier'): 3, ('anticheat', 'yolo_device'): 'cuda'})
    data = yaml.safe_load((tmp_path/'config/local.yaml').read_text(encoding='utf-8'))
    assert data == {'input': {'backend': 'esp32'}, 'bot': {'map_id': '1'},
                    'performance': {'tier': 3}, 'anticheat': {'yolo_device': 'cuda'}}
    store.save_machine({('performance', 'tier'): 2})       # 版本号跟着更新，可以接着保存
    assert yaml.safe_load((tmp_path/'config/local.yaml').read_text(encoding='utf-8'))['performance']['tier'] == 2
    (tmp_path/'config/local.yaml').write_text('bot: {map_id: "2"}\n', encoding='utf-8')
    import pytest
    with pytest.raises(ValueError, match='外部修改'):
        store.save_machine({('performance', 'tier'): 5})


def test_tools_home_opens_the_performance_page(app, paths):
    from src.ui.workspace.records import WorkspaceTools
    tools = WorkspaceTools(paths, startup={'performance': {'tier': 2}})
    tools.performance._probe = lambda: AVAILABLE
    tools.open_performance()
    assert tools.stack.currentWidget() is tools.performance and tools.performance.group.checkedId() == 2


def test_mob_backend_is_chosen_in_the_panel(app):
    store = Store({'perception': {'mobs': {'backend': 'yolo'}}})
    panel = PerformancePanel(store, {'perception': {'mobs': {'backend': 'template'}}}, probe=lambda: AVAILABLE)
    panel.refresh()
    assert panel.backend.currentData() == 'yolo' and '200010111' in panel.backend_state.text()
    assert '重启后生效' in panel.status.text() and '怪物识别 模板匹配' in panel.status.text()
    panel.backend.setCurrentIndex(panel.backend.findData('template'))
    assert panel.backend_state.text() == '不用 YOLO' and '未保存' in panel.status.text()
    panel.save()
    assert store.data['perception']['mobs']['backend'] == 'template'


def test_actual_backend_flags_a_yolo_choice_that_fell_back(app):
    panel = PerformancePanel(None, {})
    base = {'tier': 1, 'detection_fps': 12., 'tracking_fps': 30., 'localization_fps': 30., 'preview_fps': 15,
            'collectors': {}, 'yolo_device': {}, 'mob_accelerator': {}}
    panel.set_snapshot(type('S', (), {'system': {'performance': {**base,
        'mob_backend': {'requested': 'yolo', 'actual': 'yolo', 'device': 'xpu'}}}})())
    assert panel.actual_cells['mob_backend'].text() == 'YOLO（Intel 显卡（XPU））'
    panel.set_snapshot(type('S', (), {'system': {'performance': {**base, 'tier': 2,
        'mob_backend': {'requested': 'yolo', 'actual': 'template', 'device': None}}}})())
    assert '模板匹配' in panel.actual_cells['mob_backend'].text() and '没有权重' in panel.actual_cells['mob_backend'].text()


def test_panel_tier_rows_do_not_overlap_at_workspace_canvas_size(app):
    from PySide6.QtWidgets import QGridLayout, QScrollArea
    from src.ui.workspace.performance_panel import ROW_HEIGHT
    from src.ui.workspace.widgets import WORKSPACE_STYLE

    panel = PerformancePanel(
        None,
        {'performance': {'tier': 1}, 'perception': {'mobs': {'backend': 'yolo', 'accelerator': 'auto'}}},
        on_back=lambda: None,
    )
    panel.device_state.setText('本机自动会用：Intel 显卡（XPU）（Intel Arc B580 Graphics）')
    panel.accel_state.setText('本机自动会用：Intel 显卡（XPU）（Intel Arc B580 Graphics）')
    panel.backend_state.setText('有权重的地图：200010111、200010300；其他地图用模板匹配')
    panel.status.setText('本次启动用的选择：1 档 · 测谎 YOLO 自动 · 怪物识别加速 处理器（CPU） · 怪物识别 YOLO（有权重的地图）')
    panel.setStyleSheet(WORKSPACE_STYLE + '\n' + panel.styleSheet())
    panel.setFixedSize(1088, 712)
    panel.show()
    app.processEvents()

    scroll = panel.findChild(QScrollArea)
    assert scroll is not None
    box1 = scroll.widget().layout().itemAt(0).widget()
    grid = next(box1.layout().itemAt(i).layout() for i in range(box1.layout().count())
                if isinstance(box1.layout().itemAt(i).layout(), QGridLayout))
    for r in range(grid.rowCount() - 1):
        curr = grid.itemAtPosition(r, 0).widget()
        nxt = grid.itemAtPosition(r + 1, 0).widget()
        assert curr.geometry().bottom() < nxt.geometry().top()
    assert all(radio.height() == ROW_HEIGHT for radio in panel.radios.values())
    assert panel.save_btn.geometry().bottom() <= panel.height()
    panel.close()
