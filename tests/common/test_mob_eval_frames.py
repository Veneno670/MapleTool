import json

import numpy as np

from src.common.mob_eval_frames import MobEvalFrames, from_config
from src.perception.mobs import MobDetection


def det(mob_id='5120001', action='move'):
    return MobDetection(mob_id, (10., 20., 30., 40.), .93, action, 0.)


def frame():
    return np.zeros((8, 12, 4), np.uint8)    # WGC 帧带 alpha，存盘只留 BGR


def test_periodic_and_count_change_triggers_are_rate_limited(tmp_path):
    saver = MobEvalFrames(tmp_path, interval_s=30, change_interval_s=10)
    assert saver.observe(frame(), [], 0., mode='patrol')                       # 第一帧定时存
    assert not saver.observe(frame(), [], 1., mode='patrol')                   # 数量没变
    assert saver.observe(frame(), [det()], 2., mode='patrol')                  # 数量变了
    assert not saver.observe(frame(), [], 3., mode='patrol')                   # 变了但 10 秒内不再存
    assert saver.observe(frame(), [det()], 12.5, mode='patrol')                # 过了限频
    assert not saver.observe(frame(), [det()], 20., mode='patrol')
    assert saver.observe(frame(), [det()], 42.6, mode='patrol')                # 30 秒定时（含空/不变）
    assert saver.close()
    metas = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(tmp_path.glob('*.json'))]
    assert [m['reason'] for m in metas] == ['periodic', 'count_change', 'count_change', 'periodic']
    assert metas[1]['detections'][0] == {'mob_id': '5120001', 'bbox': [10., 20., 30., 40.], 'score': .93, 'action': 'move'}
    assert len(list(tmp_path.glob('*.png'))) == 4


def test_dying_mobs_do_not_count_and_idle_resets(tmp_path):
    saver = MobEvalFrames(tmp_path, interval_s=1000, change_interval_s=0)
    assert saver.observe(frame(), [det()], 0., mode='patrol')
    assert not saver.observe(frame(), [det(), det(action='die1')], 1., mode='patrol')   # 死亡动作不算数量变化
    assert not saver.observe(frame(), [], 2., mode='idle')
    assert not saver.observe(frame(), [], 3., mode='patrol')    # 空闲后第一帧没有“上一帧”，不算变化
    saver.close()


def test_max_per_run_and_extra_metadata(tmp_path):
    saver = MobEvalFrames(tmp_path, interval_s=0, max_per_run=2)
    for ts in range(4):
        saver.observe(frame(), [], float(ts), mode='patrol', extra={'map_id': '200010111'})
    assert saver.close()
    assert saver.status()['saved'] == 2 and saver.status()['suppressed'] == 2
    assert {json.loads(p.read_text(encoding='utf-8'))['map_id'] for p in tmp_path.glob('*.json')} == {'200010111'}


def test_from_config_disabled_and_enabled(tmp_path):
    assert from_config(tmp_path, {}) is None
    saver = from_config(tmp_path, {'diagnostics': {'mob_eval_frames': {'enabled': True, 'limit_mb': 1}}})
    assert saver.directory == tmp_path/'shots'/'mob_eval' and saver.limit_bytes == 2**20
