"""测试默认只加载仓库default.yaml；显式配置目录仍可测试local覆盖行为。

角色档案目录同样隔离：``load_config`` 会按 ``config/characters/<角色名>.yaml`` 叠一层
档案，而仓库里那份是玩家真实配置（例如不同的主攻技能），不隔离会让测试结果取决于
本机数据。这里在临时根下放一个空的 ``config/characters``，任何档案都不会被读到。
"""
from pathlib import Path
import tempfile

from src.common import config as app_config

# 系统 TEMP 不可写时 tempfile 会退回当前目录，pytest/torch 的临时目录就落到仓库根。
# 统一放到 .runtime/tmp（在 pytest 创建 basetemp 之前设置）。
_TMP = app_config.ROOT / '.runtime' / 'tmp'
_TMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(_TMP)


def pytest_configure(config):
    directory = tempfile.TemporaryDirectory(prefix='mapletool-test-config-')
    root = Path(directory.name)
    config_dir = root / 'config'
    config_dir.mkdir(parents=True)
    (config_dir / 'default.yaml').write_bytes((app_config.CONFIG_DIR / 'default.yaml').read_bytes())
    (config_dir / 'characters').mkdir()          # 空档案目录：不读真实角色配置
    original = app_config.load_config

    def isolated_load_config(path=None):
        return original(config_dir if path is None else path)

    app_config.load_config = isolated_load_config
    config.add_cleanup(directory.cleanup)
    config.add_cleanup(lambda: setattr(app_config, 'load_config', original))
