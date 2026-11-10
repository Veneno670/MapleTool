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
            self.data.setdefault(path[0], {})[path[1]] = value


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
    assert store.saved == [{('performance', 'tier'): 4, ('anticheat', 'yolo_device'): 'cuda'}]
    assert '重启后生效' in panel.status.text() and '运行中：1 档' in panel.status.text()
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
