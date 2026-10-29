"""包之间的依赖方向：底层不准导入上层，正式代码不准导入 scripts/tools。

层级（低 → 高）：
  common
  window / input / capture
  topology / minimap / player / world / perception / motion / recovery / anticheat / bridge
  combat
  core
  ui / app
同层之间允许互相导入；跨层只能从高往低。
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'

LEVEL = {
    'common': 0,
    'window': 1, 'input': 1, 'capture': 1,
    'topology': 2, 'minimap': 2, 'player': 2, 'world': 2, 'perception': 2,
    'motion': 2, 'recovery': 2, 'anticheat': 2, 'bridge': 2,
    'bundle_parser': 2, 'mapimport': 2,
    'combat': 3,
    'core': 4,
    'ui': 5, 'app': 5,
}

# 已知例外：随旧版人物识别一起删除（整理阶段 4）。
ALLOWED = {
    ('src/common/config.py', 'src.player.backend'),
}


def package_of(module):
    parts = module.split('.')
    return parts[1] if parts[0] == 'src' and len(parts) > 1 else None


def imports(path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_every_src_package_has_a_level():
    packages = {p.name for p in SRC.iterdir() if p.is_dir() and (p / '__init__.py').exists()}
    packages |= {p.stem for p in SRC.glob('*.py') if p.stem != '__init__'}
    assert packages <= set(LEVEL), f'新包需要在 LEVEL 里登记层级: {sorted(packages - set(LEVEL))}'


def test_src_imports_only_downward():
    violations = []
    for path in sorted(SRC.rglob('*.py')):
        relative = path.relative_to(ROOT).as_posix()
        own = path.relative_to(SRC).parts[0].removesuffix('.py')
        for module in imports(path):
            if module.split('.')[0] in ('scripts', 'tools'):
                violations.append(f'{relative} -> {module}（正式代码不能依赖 scripts/tools）')
                continue
            target = package_of(module)
            if target is None or target == own or (relative, module) in ALLOWED:
                continue
            if LEVEL.get(target, 99) > LEVEL[own]:
                violations.append(f'{relative} -> {module}')
    assert not violations, '反向依赖:\n' + '\n'.join(violations)
