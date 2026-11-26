"""脚点标定：用地面线（y）和绳子（x）从运行日志算 feet_offset。"""
import json

import pytest

from src.player.feet_calibration import (apply, calibrate, decide, default_feet_offset, offsets_by_sha,
                                         sha256_file, Sample)

MAP = {'footholds': [{'id': 1, 'x1': -500, 'y1': 100, 'x2': 500, 'y2': 100},
                     {'id': 2, 'x1': 0, 'y1': 0, 'x2': 0, 'y2': 100}],          # 竖墙不算地面
       'ladderRopes': [{'id': 7, 'l': 1, 'x': 200, 'y1': -200, 'y2': 80}]}


def write_maps(root):
    (root/'maps/m1').mkdir(parents=True)
    (root/'maps/m1/map.json').write_text(json.dumps(MAP), encoding='utf-8')
    return root/'maps'


def write_meta(root, offset=(1.5, -14.5)):
    directory = root/'templates/abc123'
    directory.mkdir(parents=True)
    meta = directory/'meta.json'
    meta.write_text(json.dumps({'character': 't', 'feet_offset': list(offset)}, indent=2), encoding='utf-8')
    return meta


def perception(world, reason='name', grounded=True, settled=True, rope=None, identity='locked'):
    return {'kind': 'perception', 'data': {
        'pose': {'rope': rope},
        'self': {'identity': identity, 'reason': reason, 'world_camera': world,
                 'diag': {'backend': 'tracking', 'grounded': grounded, 'settled': settled}}}}


def write_run(root, name, meta, rows, map_id='m1'):
    run = root/'runs'/name
    run.mkdir(parents=True)
    sha = sha256_file(meta)
    (run/'manifest.json').write_text(json.dumps({'character_template_sha256': {
        str(meta.parent/'meta.json').replace('/', '\\'): sha}}), encoding='utf-8')
    lines = [json.dumps({'kind': 'localization', 'data': {'map_id': map_id}}, separators=(',', ':'))]
    lines += [json.dumps(r, separators=(',', ':')) for r in rows]
    (run/'records-000001.jsonl').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    return run


def biased_rows(dx=4, dy=-1, ground=150, rope=40):
    """脚点整体偏右 dx、偏上 |dy|（和 11-26 日志一样）。"""
    rows = [perception([-300+i, 100+dy], reason='name' if i % 2 else 'medal') for i in range(ground)]
    rows += [perception([200+dx, -100+i], grounded=False, settled=False, rope=7) for i in range(rope)]
    # 这些都不能算进样本
    rows += [perception([10, 100-25])]                                  # 跳起来了（离地面线太远）
    rows += [perception([10, 100], settled=False)]                      # 没停稳
    rows += [perception([10, 100], reason='appearance')]                # 弱线索
    rows += [perception([10, 100], identity='lost')]
    rows += [perception(None)]
    rows += [perception([200+dx, -195], grounded=False, rope=7)]         # 刚抓绳（离上端太近）
    return rows


def test_default_offset_matches_two_calibrated_templates():
    # 11-26 用日志标定过的两份模板（小萌新鸭 f561 / 63ee）
    assert default_feet_offset((64, 16), (6, 2, 52, 13)) == [-2., -13.]
    assert default_feet_offset((55, 15), (1, 0, 52, 14)) == [-2.5, -13.5]


def test_calibrate_finds_bias_and_apply_writes_history(tmp_path):
    maps, meta = write_maps(tmp_path), write_meta(tmp_path)
    write_run(tmp_path, 'r1', meta, biased_rows())
    report = calibrate(meta, [tmp_path/'runs/r1'], maps)
    x, y = report.axes['x'], report.axes['y']
    assert (len(x.samples), len(y.samples)) == (40, 150)
    assert x.ok and x.proposed == -2.5 and x.correction == -4
    assert y.ok and y.proposed == -13.5 and y.correction == 1
    before = sha256_file(meta)

    new, backup = apply(report)
    assert new == [-2.5, -13.5] and backup.is_file()
    doc = json.loads(meta.read_text(encoding='utf-8'))
    assert doc['feet_offset'] == [-2.5, -13.5]
    assert doc['feet_calibration']['history'][-1]['meta_sha256_before'] == before
    # 旧运行按历史口径换算：再标一次结果不变、不用再改
    again = calibrate(meta, [tmp_path/'runs/r1'], maps)
    assert again.axes['x'].proposed == -2.5 and again.axes['x'].correction == 0
    assert apply(again) is None
    assert offsets_by_sha(meta)[before] == [1.5, -14.5]


def test_runs_with_unknown_template_version_are_skipped(tmp_path):
    maps, meta = write_maps(tmp_path), write_meta(tmp_path)
    write_run(tmp_path, 'old', meta, biased_rows())
    meta.write_text(json.dumps({'character': 't', 'feet_offset': [0, -10]}), encoding='utf-8')  # 手改、无记录
    report = calibrate(meta, [tmp_path/'runs/old'], maps)
    assert report.runs_skipped == ['old'] and not report.axes['y'].samples


def test_other_template_runs_are_ignored(tmp_path):
    maps, meta = write_maps(tmp_path), write_meta(tmp_path)
    run = write_run(tmp_path, 'other', meta, biased_rows())
    (run/'manifest.json').write_text(json.dumps({'character_template_sha256': {
        'C:\\x\\templates\\zzz\\meta.json': sha256_file(meta)}}), encoding='utf-8')
    report = calibrate(meta, [run], maps)
    assert report.runs_used == [] and report.runs_skipped == []


@pytest.mark.parametrize('samples, why', [
    ([Sample('y', 'm1', 'name', -13.5)]*20, '样本不够'),
    ([Sample('y', 'm1', 'name', -13.5)]*60+[Sample('y', 'm1', 'name', -20.)]*60, '太分散'),
    ([Sample('y', 'm1', 'name', -13.5)]*100+[Sample('y', 'm2', 'name', -18.)]*20, '不一致'),
    ([Sample('y', 'm1', 'name', 10.)]*120, '过大'),
])
def test_decide_refuses_doubtful_results(samples, why):
    result = decide('y', -13.5 if why != '过大' else -14.5, samples)
    assert not result.ok and why in result.why


def test_decide_without_rope_samples_explains():
    result = decide('x', 1.5, [])
    assert not result.ok and '绳子' in result.why
