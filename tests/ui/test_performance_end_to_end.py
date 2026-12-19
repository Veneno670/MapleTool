"""性能档位从界面到模块的整条链：界面保存 → local.yaml → 重新加载配置 → 核心里各模块真的按它启停。"""
import shutil
from types import SimpleNamespace

import yaml

from src.common.config import CONFIG_DIR, load_config

NO_GPU = {'cpu': (True, ''), 'cuda': (False, '没有检测到英伟达显卡'), 'xpu': (False, '没有检测到可用的 Intel 显卡')}


LOCAL = {'input': {'backend': 'sendinput'}}


def copy_config(tmp_path):
    """隔离的配置目录：仓库的 default.yaml + 一份示例 local.yaml，不读真实的本机配置和角色档案
    （用真实角色配置建核心会改写 data/maps 下的拓扑缓存）。"""
    config_dir = tmp_path/'config'
    (config_dir/'characters').mkdir(parents=True)
    shutil.copy(CONFIG_DIR/'default.yaml', config_dir/'default.yaml')
    (config_dir/'local.yaml').write_text(yaml.safe_dump(LOCAL), encoding='utf-8')
    return config_dir


def test_choice_saved_in_the_panel_reaches_the_running_modules(app, tmp_path, monkeypatch):
    from src.core import ConsoleCore
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.performance_panel import PerformancePanel
    config_dir = copy_config(tmp_path)
    before = load_config(config_dir)
    panel = PerformancePanel(LiveConfigStore(tmp_path, startup=before), before, probe=lambda: NO_GPU)
    panel.refresh()
    panel.radios[5].setChecked(True)
    panel.device.setCurrentIndex(panel.device.findData('cpu'))
    panel.accel.setCurrentIndex(panel.accel.findData('cpu'))
    assert panel.backend.currentData() == 'yolo'                # 默认 YOLO
    panel.backend.setCurrentIndex(panel.backend.findData('template'))
    panel.save()
    assert '重启后生效' in panel.status.text() or '本次启动用的选择：5 档' in panel.status.text()

    # 1. 文件里写对了，别的本机设置原样保留
    saved = yaml.safe_load((config_dir/'local.yaml').read_text(encoding='utf-8'))
    assert saved == {**LOCAL, 'performance': {'tier': 5}, 'anticheat': {'yolo_device': 'cpu'},
                     'perception': {'mobs': {'accelerator': 'cpu', 'backend': 'template'}}}

    # 2. 重新加载（相当于重启）后配置按档位生效
    cfg = load_config(config_dir)
    assert (cfg['perception']['fps'], cfg['perception']['tracking_fps'], cfg['vision']['fps'], cfg['preview']['fps']) == (5, 12, 15, 4)
    assert cfg['diagnostics']['mob_tracks'] is False
    assert cfg['diagnostics']['motion_video']['enabled'] == before['diagnostics']['motion_video']['enabled']

    # 3. 核心里的模块真的按它启停（读模块自身状态，不读配置）
    cfg['runtime']['dir'] = str(tmp_path/'runtime')
    cfg['window']['title'] = '__no_such_window__'
    monkeypatch.setenv('LIE_YOLO_DEVICE', 'placeholder')        # 结束后恢复，不影响别的测试
    from src.capture.card import RemoteScreen
    monkeypatch.setattr('src.core.RemoteScreen',
                        lambda c, **kw: RemoteScreen(c, backend_factory=lambda: None, start=False, **kw))
    fake_mouse = SimpleNamespace(client_to_screen=lambda *a: None, move=lambda *a: None,
                                 key_down=lambda *a: False, cursor=lambda: None, flush=lambda: None)
    fake_input = SimpleNamespace(send=lambda key, down: None, mouse_backend=lambda **kw: fake_mouse)
    core = ConsoleCore(cfg, input_backend=fake_input)
    try:
        state = core.performance_state()
        assert state['tier'] == 5
        assert (state['detection_fps'], state['tracking_fps'], state['localization_fps'], state['preview_fps']) == (5., 12., 15., 4)
        collectors = state['collectors']
        assert collectors['mob_tracks'] is False
        assert collectors['motion_video'] is bool(before['diagnostics']['motion_video']['enabled'])
        if collectors['motion_video']:
            assert collectors['motion_video_fps'] == 3
        assert state['yolo_device'] == {'requested': 'cpu', 'selected': 'cpu', 'actual': 'cpu', 'notice': ''}
        assert state['mob_accelerator'] == {'requested': 'cpu', 'actual': 'cpu'}
        assert state['mob_backend'] == {'requested': 'template', 'actual': 'template', 'device': None}
        assert core.status()['performance'] == state
        # 面板的「当前实际状态」显示的就是这份状态
        panel.set_snapshot(SimpleNamespace(system={'performance': state}))
        text = panel.actual_text()
        assert '5 档' in text and '怪物识别：5 次/秒' in text and '界面预览：4 帧/秒' in text
        assert '测谎 YOLO：处理器（CPU）' in text and '未生效' not in text
        assert '怪物轨迹：关' in text
    finally:
        core.shutdown()


def test_panel_flags_a_device_that_did_not_take_effect(app):
    from src.ui.workspace.performance_panel import PerformancePanel
    panel = PerformancePanel(None, {})
    panel.set_snapshot(SimpleNamespace(system={'performance': {
        'tier': 3, 'detection_fps': 8., 'tracking_fps': 20., 'localization_fps': 22., 'preview_fps': 10,
        'collectors': {'mob_tracks': True, 'motion_video': True},
        'yolo_device': {'requested': 'cuda', 'selected': 'xpu', 'actual': 'xpu'},
        'mob_accelerator': {'requested': 'cuda', 'actual': 'cpu'}}}))
    text = panel.actual_text()
    assert text.count('未生效') == 2 and 'Intel 显卡' in text and '3 档' in text
    for name in ('怪物轨迹', '异常录像'):
        assert f'{name}：开' in text
    assert panel.actual_cells['motion_video'].text() == '开'      # 没给录像帧率时不显示括号
