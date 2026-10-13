"""测试默认只加载仓库default.yaml；显式配置目录仍可测试local覆盖行为。"""
from pathlib import Path
import tempfile

from src.common import config as app_config


def pytest_configure(config):
    directory = tempfile.TemporaryDirectory(prefix='mapletool-test-config-')
    root = Path(directory.name)
    (root/'default.yaml').write_bytes((app_config.CONFIG_DIR/'default.yaml').read_bytes())
    original = app_config.load_config

    def isolated_load_config(config_dir=None):
        return original(root if config_dir is None else config_dir)

    app_config.load_config = isolated_load_config
    config.add_cleanup(directory.cleanup)
    config.add_cleanup(lambda: setattr(app_config, 'load_config', original))
