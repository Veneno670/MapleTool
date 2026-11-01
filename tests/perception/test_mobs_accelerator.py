"""怪物检测颜色索引的显卡后端：输出必须与 CPU 逐位相同。用 torch 的 CPU 设备跑同一份代码，不需要显卡。"""
import json

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.perception import mobs
from src.perception.mobs import MobDetector, _ColorIndex

torch = pytest.importorskip('torch')


def _palette(seed=0):
    rng = np.random.default_rng(seed)
    palette = np.zeros(1 << 18, bool)
    palette[rng.integers(0, 1 << 18, 30000)] = True
    return palette


def test_torch_index_matches_cpu_bit_for_bit():
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 256, (120, 200, 3), np.uint8)
    frame[40:80, 50:120] = (12, 200, 90)          # 大片同色：检验同色按下标升序（稳定排序）
    cfg = {'search_box': [5, 3, 180, 110], 'exclude': [[0, 0, 30, 30], [150, 60, 40, 40]]}
    palette = _palette()
    palette[MobDetector._color_codes(np.array([[[12, 200, 90]]], np.uint8))[0, 0]] = True
    cpu_flat, cpu_values = _ColorIndex(palette, cfg).build(frame)
    gpu_flat, gpu_values = mobs._TorchColorIndex(palette, cfg, 'cpu').build(frame)
    assert len(cpu_flat) > 2800
    assert np.array_equal(cpu_flat, gpu_flat) and np.array_equal(cpu_values, gpu_values)
    assert np.all(np.diff(cpu_values) >= 0)
    same = cpu_values[:-1] == cpu_values[1:]
    assert np.all(np.diff(cpu_flat)[same] > 0)
    # 排除区与搜索框外的像素都不进索引
    ys, xs = np.divmod(cpu_flat, frame.shape[1])
    assert not np.any((xs < 30) & (ys < 30)) and xs.min() >= 5 and ys.max() < 113


def test_index_follows_config_changes_after_construction():
    frame = np.full((40, 60, 3), 100, np.uint8)
    palette = np.zeros(1 << 18, bool)
    palette[MobDetector._color_codes(frame[:1, :1])[0, 0]] = True
    cfg = {'exclude': []}
    index = _ColorIndex(palette, cfg)
    assert len(index.build(frame)[0]) == 40 * 60
    cfg['exclude'] = [[0, 0, 60, 20]]
    assert len(index.build(frame)[0]) == 20 * 60


def test_unavailable_accelerator_falls_back_to_cpu(tmp_path, monkeypatch):
    monkeypatch.setattr(mobs, '_torch_device', lambda requested: (None, f'{requested} 不可用'))
    cfg = {**load_config()['perception']['mobs'], 'accelerator': 'cuda'}
    detector = MobDetector(ROOT / 'data/templates/mobs', ['0130100'], cfg)
    assert detector.accelerator == 'cpu' and type(detector._index) is _ColorIndex
    assert any('cuda 不可用' in w for w in detector.asset_warnings)


def test_auto_without_cuda_stays_on_cpu_silently(monkeypatch):
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    assert mobs._torch_device('auto') == (None, '')
    assert mobs._torch_device('cpu') == (None, '')


@pytest.mark.parametrize('file', ['m4-tree-parts.png', 'm4-orange-pillar.png', 'm4-orange-clipped.png',
                                  'm4-snail-clipped.png'])
def test_real_frames_detect_identically_on_torch_path(file, monkeypatch):
    annotation = json.loads((ROOT / 'tests/fixtures/m4-annotations.json').read_text(encoding='utf-8'))[file]
    image = cv2.imread(str(ROOT / 'tests/fixtures' / file))
    cfg = {**load_config()['perception']['mobs'], 'exclude': [],
           'search_box': [0, 0, image.shape[1], image.shape[0]]}
    cpu = MobDetector(ROOT / 'data/templates/mobs', [annotation['mob_id']], {**cfg, 'accelerator': 'cpu'})
    monkeypatch.setattr(mobs, '_torch_device', lambda requested: ('cpu', ''))
    gpu = MobDetector(ROOT / 'data/templates/mobs', [annotation['mob_id']], {**cfg, 'accelerator': 'cuda'})
    assert isinstance(gpu._index, mobs._TorchColorIndex)
    expected, got = cpu.detect(image, 1.), gpu.detect(image, 1.)
    assert expected and got == expected
