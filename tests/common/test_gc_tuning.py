from src.common import gc_tuning


def spy(monkeypatch):
    """不在测试进程里真的冻结几十万个对象：只记录调用顺序。"""
    calls = []
    monkeypatch.setattr(gc_tuning, '_frozen', False)
    monkeypatch.setattr(gc_tuning.gc, 'collect', lambda *a: calls.append('collect') or 0)
    monkeypatch.setattr(gc_tuning.gc, 'freeze', lambda: calls.append('freeze'))
    monkeypatch.setattr(gc_tuning.gc, 'get_freeze_count', lambda: 1000*calls.count('freeze'))
    return calls


def test_refreeze_does_nothing_until_the_host_froze_once(monkeypatch):
    calls = spy(monkeypatch)
    assert gc_tuning.refreeze('开始巡逻') == 0
    assert calls == []


def test_freeze_collects_first_and_later_refreeze_repeats_it(monkeypatch):
    calls = spy(monkeypatch)
    assert gc_tuning.freeze_long_lived('启动完成') == 1000
    assert calls == ['collect', 'freeze']       # 先回收，免得把循环垃圾一起冻住
    assert gc_tuning.refreeze('开始巡逻') == 2000
    assert calls == ['collect', 'freeze', 'collect', 'freeze']
