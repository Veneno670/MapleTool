import json

import numpy as np

from src.common.minimap_evidence import MinimapEvidence, from_config
from src.minimap.tracker import MinimapResult
from src.world.localizer import Pose

BOX = (10, 116, 130, 103)


def _pose(t, dot=None, *, ok=True, offset=(0, 0)):
    if not ok:
        return Pose(False, 'standalone_yellow_missing', t,
                    minimap=MinimapResult(False, 'standalone_yellow_missing', inner_box=BOX, timestamp=t))
    minimap = MinimapResult(True, inner_box=BOX, offset=offset, match_score=1., dot_local=dot,
                            dot_canvas=dot, dot_area=36, timestamp=t, confidence=.9)
    return Pose(True, '', t, raw_x=0., raw_y=0., x=0., feet_y=0., platform_id=19, minimap=minimap)


def _frame():
    return np.zeros((768, 1366, 3), np.uint8)


def _files(directory, suffix):
    return sorted(p.name for p in directory.glob('*' + suffix))


def test_flapping_dot_saves_jump_and_missing_with_reference(tmp_path):
    evidence = MinimapEvidence(tmp_path)
    frame = _frame()
    assert evidence.observe(frame, _pose(0., (72.5, 62.5)), 0., mode='recovering') is None
    assert evidence.observe(frame, _pose(.2, (72.5, 56.5)), .2, mode='recovering') is None
    # 跳回刚才的位置才是抖动
    assert evidence.observe(frame, _pose(.4, (72.5, 62.5)), .4, mode='recovering') == 'dot_jump'
    assert evidence.observe(frame, _pose(1.5, ok=False), 1.5, mode='recovering') == 'yellow_missing'
    assert evidence.close()
    metas = [json.loads((tmp_path/name).read_text(encoding='utf-8')) for name in _files(tmp_path, '.json')]
    assert sorted(m['reason'] for m in metas) == ['dot_jump', 'yellow_missing']
    jump = next(m for m in metas if m['reason'] == 'dot_jump')
    assert jump['pose']['minimap']['dot'] == (72.5, 62.5) or jump['pose']['minimap']['dot'] == [72.5, 62.5]
    assert jump['reference_pose']['minimap']['dot'] in ((72.5, 56.5), [72.5, 56.5])
    # 10-31 实测误判：掉落 0.36s 内黄点单向下移 14px，不是抖动
    falling = MinimapEvidence(tmp_path/'fall')
    for t, y in ((0., 57.5), (.36, 71.5), (.4, 73.5)):
        assert falling.observe(frame, _pose(t, (46.5, y)), t, mode='patrol') is None
    # 小地图框外扩 8px 裁图，现场图与对照图都在
    assert jump['crop_box'] == [2, 108, 146, 119]
    assert (tmp_path/jump['frame_path']).exists() and (tmp_path/jump['reference_path']).exists()


def test_normal_motion_scrolling_and_idle_do_not_trigger(tmp_path):
    evidence = MinimapEvidence(tmp_path)
    frame = _frame()
    # 跳跃/下落每帧纵向变化不到 2px；横向走动不算跳变
    for i, dot in enumerate([(70, 50), (70, 51.5), (70, 53), (72, 57), (74, 61)]):
        assert evidence.observe(frame, _pose(i*.04, dot), i*.04, mode='patrol') is None
    # 小地图卷动（偏移变了）时点位跳变是正常的
    assert evidence.observe(frame, _pose(.3, (74, 70), offset=(0, 9)), .3, mode='patrol') is None
    # 待机、暂停不留证据
    assert evidence.observe(frame, _pose(.4, ok=False), .4, mode='idle') is None
    assert evidence.observe(frame, _pose(.5, ok=False), .5, mode='paused') is None
    assert evidence.close()
    assert _files(tmp_path, '.json') == []


def test_rate_limit_run_cap_and_disk_budget(tmp_path):
    evidence = MinimapEvidence(tmp_path, min_interval_s=1., max_per_run=3)
    frame = _frame()
    reasons = [evidence.observe(frame, _pose(t, ok=False), t, mode='patrol')
               for t in (0., .5, 1., 1.2, 2., 3., 4.)]
    assert reasons == ['yellow_missing', None, 'yellow_missing', None, 'yellow_missing', None, None]
    assert evidence.status()['saved'] == 3 and evidence.status()['suppressed'] == 2
    assert evidence.close()
    assert len(_files(tmp_path, '.json')) == 3

    # 超出总字节上限时从最旧的删起，目录不会无限增长
    small = MinimapEvidence(tmp_path/'small', min_interval_s=0., limit_bytes=4000)
    for t in range(5):
        small.observe(frame, _pose(float(t), ok=False), float(t), mode='patrol')
    assert small.close()
    remaining = list((tmp_path/'small').iterdir())
    assert sum(p.stat().st_size for p in remaining) <= 4000
    assert not any('-0000-' in p.name for p in remaining)


def test_config_can_disable(tmp_path):
    assert from_config(tmp_path, {'diagnostics': {'minimap_evidence': {'enabled': False}}}) is None
    built = from_config(tmp_path, {'diagnostics': {'minimap_evidence': {'limit_mb': 2, 'max_per_run': 5}}})
    assert built.limit_bytes == 2*2**20 and built.max_per_run == 5
    assert built.directory == tmp_path/'shots'/'minimap'
