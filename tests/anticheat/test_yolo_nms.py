"""XPU 上把 ultralytics 的 Python 循环 NMS 换成 CPU torchvision.ops.nms：结果必须与原版逐框一致。"""
import pytest

torch = pytest.importorskip('torch')
pytest.importorskip('torchvision')
nms = pytest.importorskip('ultralytics.utils.nms')

from src.anticheat.tracker import yolo_tracker  # noqa: E402


@pytest.fixture
def original_nms(monkeypatch):
    original = nms.TorchNMS.nms
    monkeypatch.setattr(nms.TorchNMS, 'nms', staticmethod(original))
    monkeypatch.setattr(yolo_tracker, '_cpu_nms_installed', False)
    return original


def _boxes(seed, count):
    generator = torch.Generator().manual_seed(seed)
    xy = torch.rand(count, 2, generator=generator) * 600
    wh = 20 + torch.rand(count, 2, generator=generator) * 120
    scores = torch.rand(count, generator=generator)
    return torch.cat([xy, xy + wh], 1), scores


@pytest.mark.parametrize('seed,count,iou', [(0, 15, .6), (1, 120, .6), (2, 40, .3), (3, 1, .6)])
def test_cpu_nms_keeps_exactly_the_same_boxes(original_nms, seed, count, iou):
    boxes, scores = _boxes(seed, count)
    expected = original_nms(boxes, scores, iou)
    yolo_tracker._install_cpu_nms_for_xpu()
    got = nms.TorchNMS.nms(boxes, scores, iou)
    assert got.device == boxes.device and torch.equal(got, expected)


def test_install_is_idempotent(original_nms):
    yolo_tracker._install_cpu_nms_for_xpu()
    first = nms.TorchNMS.nms
    yolo_tracker._install_cpu_nms_for_xpu()
    assert nms.TorchNMS.nms is first and first is not original_nms
