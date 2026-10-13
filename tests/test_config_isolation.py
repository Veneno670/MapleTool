"""默认离线测试不受本机实机配置影响，显式目录保留生产覆盖语义。"""
from src.common.config import load_config


def test_explicit_directory_still_loads_local_override(tmp_path):
    (tmp_path/'default.yaml').write_text('sweep:\n  rebuild_threshold: 0.15\n', encoding='utf-8')
    (tmp_path/'local.yaml').write_text('sweep:\n  rebuild_threshold: 0\n', encoding='utf-8')
    assert load_config(tmp_path)['sweep']['rebuild_threshold'] == 0
    assert load_config()['sweep']['rebuild_threshold'] == .15
