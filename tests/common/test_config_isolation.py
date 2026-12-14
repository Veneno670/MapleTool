"""默认离线测试不受本机实机配置影响，显式目录保留生产覆盖语义。"""
from src.common.config import load_config


def test_explicit_directory_still_loads_local_override(tmp_path):
    (tmp_path/'default.yaml').write_text('perception:\n  mobs:\n    template_max_fps: 12\n', encoding='utf-8')
    (tmp_path/'local.yaml').write_text('perception:\n  mobs:\n    template_max_fps: 8\n', encoding='utf-8')
    assert load_config(tmp_path)['perception']['mobs']['template_max_fps'] == 8
    assert load_config()['perception']['mobs']['template_max_fps'] == 12
