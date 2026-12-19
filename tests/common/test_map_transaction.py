"""Exercise the real import commit using tiny local assets, without a game installation."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src.mapimport import importer, worker


@pytest.fixture
def staged_map(tmp_path, monkeypatch):
    mid = '103000202'
    maps = tmp_path/'maps'
    target = maps/mid
    (target/'patrol_routes').mkdir(parents=True)
    (target/'patrol_routes'/'keep.json').write_text('user')
    (tmp_path/'.runtime').mkdir()
    monkeypatch.setattr(importer, 'ROOT', tmp_path)
    monkeypatch.setattr('src.common.config.ROOT', tmp_path)
    args = SimpleNamespace(map_id=mid, source=str(tmp_path), force=True)

    def seed(folder, version):
        folder.mkdir(parents=True, exist_ok=True)
        (folder/'map.json').write_text(json.dumps(dict(map_id=mid, version=version,
            scene={'file':'scene.png'})))
        for name in ('minimap.png', 'scene.png'):
            Image.new('RGB',(10,10), (version,0,0)).save(folder/name)

    seed(target, 1)

    def generate(map_id, source, root):
        seed(root/mid, 2)
        (root/mid/'render-report.json').write_text('{"status":"ok"}')
        return root/mid/'map.json', 'imported', {}

    monkeypatch.setattr(importer, 'ensure_map', generate)
    return args, maps, target


def check_generation(target, version):
    assert json.loads((target/'map.json').read_text())['version'] == version
    for name in ('minimap.png', 'scene.png'):
        with Image.open(target/name) as image:
            assert image.getpixel((0,0))[0] == version
    assert (target/'render-report.json').exists() == (version == 2)
    assert (target/'patrol_routes'/'keep.json').read_text() == 'user'


@pytest.mark.parametrize('crash', [False, True])
def test_failed_last_replace_restores_every_resource(staged_map, monkeypatch, crash):
    args, maps, target = staged_map
    replace = Path.replace
    failure = SystemExit if crash else PermissionError
    def interrupt(path, dest):
        if dest == target/'map.json':
            raise failure('simulated')
        return replace(path, dest)

    with monkeypatch.context() as m:
        m.setattr(Path, 'replace', interrupt)
        with pytest.raises(failure):
            worker._run_import(args, maps)
    if crash:
        assert worker.import_in_progress(target)
        worker.recover_pending_imports(maps)
    assert not worker.import_in_progress(target)
    check_generation(target, 1)
    worker._run_import(args, maps)
    check_generation(target, 2)


def test_broken_image_cannot_replace_existing_map(staged_map, monkeypatch):
    args, maps, target = staged_map
    generate = importer.ensure_map

    def broken(*args):
        result = generate(*args)
        (result[0].parent/'scene.png').write_bytes(b'broken')
        return result

    monkeypatch.setattr(importer, 'ensure_map', broken)
    with pytest.raises((ValueError, OSError)):
        worker._run_import(args, maps)
    check_generation(target, 1)
