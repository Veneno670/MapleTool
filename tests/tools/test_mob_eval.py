import json
import shutil
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src.common.config import ROOT
from tools.mob_eval import annotate, dataset, evaluate
from tools.mob_eval.detectors import parse_overrides
from tools.mob_eval.metrics import aggregate, match_frame


def label(mob='A', box=(100, 100, 40, 40), **extra):
    return {'mob_id': mob, 'bbox': list(box), 'state': 'alive', 'ignore': False, 'tags': [], **extra}


def det(mob='A', box=(100, 100, 40, 40), action='move', score=.9):
    return {'mob_id': mob, 'bbox': list(box), 'action': action, 'score': score}


def kinds(events):
    return sorted(e['kind'] for e in events)


def test_match_counts_tp_fp_fn_and_center_error():
    events = match_frame([label(), label(box=(300, 100, 40, 40))],
                         [det(box=(103, 101, 40, 40)), det(box=(600, 50, 30, 30))])
    assert kinds(events) == ['fn', 'fp', 'tp']
    g = aggregate([{'map_id': 'm', 'tags': [], 'events': events}])['all']
    assert (g['tp'], g['fp'], g['fn']) == (1, 1, 1)
    assert g['precision'] == g['recall'] == .5 and g['center_dx_median'] == 3


def test_hand_drawn_visible_box_matches_amodal_template_box_by_mutual_centers():
    # 半出屏：人工只框可见部分，检测是整身框，IoU < 0.3 但中心互含
    events = match_frame([label(box=(0, 100, 20, 40))], [det(box=(-25, 95, 50, 50))])
    assert kinds(events) == ['tp']


def test_dead_species_ignore_and_ui_rules():
    events = match_frame(
        [label(state='dead'), label(box=(300, 100, 40, 40), state='dead'), label(box=(500, 100, 40, 40)),
         label(box=(700, 100, 40, 40), ignore=True), label(box=(0, 0, 30, 30)), label(box=(900, 100, 40, 40))],
        [det(), det(box=(300, 100, 40, 40), action='die1'), det('B', box=(500, 100, 40, 40)),
         det(box=(700, 100, 40, 40)), det(box=(900, 100, 40, 40), action='die1'), det(box=(1100, 50, 20, 20), action='die1')],
        exclude=[[0, 0, 50, 50]])
    assert kinds(events) == ['alive_as_dead', 'dead_as_alive', 'dead_ok', 'ignored', 'stray_die', 'wrong_species']
    groups = aggregate([{'map_id': 'm', 'tags': ['effects'], 'events': events}])
    assert (groups['all']['fp'], groups['all']['fn'], groups['all']['tp']) == (2, 2, 0)
    assert groups['mob:B']['fp'] == 1 and groups['mob:A']['fn'] == 2 and groups['mob:A']['fp'] == 1
    assert groups['mob:A']['alive_as_dead'] == 1 and groups['tag:effects']['fp'] == 2


def test_label_tag_groups_report_recall_only():
    events = match_frame([label(tags=['occluded']), label(box=(300, 100, 40, 40), tags=['occluded'])], [det()])
    g = aggregate([{'map_id': 'm', 'tags': [], 'events': events}])['label:occluded']
    assert g['recall'] == .5 and g['precision'] is None


def test_clean_label_validates_and_drops_unknown_fields():
    clean = dataset.clean_label({'mob_id': 5120001, 'bbox': [1, 2, 3, 4], 'tags': ['occluded', 'nope'], 'x': 1})
    assert clean == {'mob_id': '5120001', 'bbox': [1., 2., 3., 4.], 'state': 'alive', 'ignore': False,
                     'tags': ['occluded'], 'from': 'manual'}
    with pytest.raises(ValueError):
        dataset.clean_label({'mob_id': 'a', 'bbox': [1, 2, 0, 4]})
    with pytest.raises(ValueError):
        dataset.clean_label({'mob_id': 'a', 'bbox': [1, 2, 3, 4], 'state': 'gone'})
    assert not dataset.valid_name('../x') and not dataset.valid_name('a/b') and dataset.valid_name('stops-1.2_a')


def test_parse_overrides_yaml_values():
    assert parse_overrides(['match_threshold=0.8', 'part_grid_by_id.1210102=[4, 3]']) == {
        'match_threshold': .8, 'part_grid_by_id.1210102': [4, 3]}
    with pytest.raises(ValueError):
        parse_overrides(['nothing'])


def _dataset(tmp_path, labels, reviewed=True):
    frames = dataset.frames_dir(tmp_path)
    frames.mkdir(parents=True)
    shutil.copyfile(ROOT/'tests/fixtures/m4-tree-parts.png', frames/'tree.png')
    dataset.save({'name': 'tree', 'source': 'fixture', 'map_id': 'm4', 'mob_ids': ['0130100'], 'reviewed': reviewed,
                  'tags': [], 'labels': labels, 'hints': []}, tmp_path)


def test_evaluate_runs_real_detector_on_real_frame(tmp_path):
    bbox = json.loads((ROOT/'tests/fixtures/m4-annotations.json').read_text(encoding='utf-8'))['m4-tree-parts.png']['bbox']
    _dataset(tmp_path, [label('0130100', bbox)])
    overrides = {'exclude': [], 'search_box': [0, 0, 2000, 2000]}
    report = evaluate.run(tmp_path, overrides=overrides)
    assert report['frames'] == 1 and report['groups']['all']['recall'] == 1.
    assert 'all' in evaluate.markdown(report, report)
    # 未审核的帧默认不评
    dataset.save({**dataset.load('tree', tmp_path), 'reviewed': False}, tmp_path)
    assert evaluate.run(tmp_path, overrides=overrides)['frames'] == 0
    assert evaluate.run(tmp_path, overrides=overrides, include_unreviewed=True)['frames'] == 1


@pytest.fixture
def server(tmp_path):
    _dataset(tmp_path, [label('0130100', (30, 30, 64, 51))], reviewed=False)
    httpd = annotate.serve(tmp_path, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{httpd.server_port}', tmp_path
    httpd.shutdown()
    httpd.server_close()


def _get(url):
    with urlopen(url, timeout=5) as r:
        return r.status, r.read()


def _post(url, body):
    request = Request(url, data=json.dumps(body).encode('utf-8'), method='POST')
    with urlopen(request, timeout=5) as r:
        return json.loads(r.read())


def test_annotate_server_lists_serves_and_saves(server):
    base, root = server
    status, body = _get(base + '/api/frames')
    listing = json.loads(body)
    assert listing['frames'] == [{'name': 'tree', 'map_id': 'm4', 'reviewed': False, 'labels': 1, 'tags': []}]
    assert 'frozen' in listing['label_tags']
    assert _get(base + '/img?name=tree')[1][:4] == b'\x89PNG'
    assert _get(base + '/tpl?mob_id=0130100')[1][:4] == b'\x89PNG'
    assert b'<canvas' in _get(base + '/')[1]
    saved = _post(base + '/api/frame?name=tree', {'labels': [label('0130100', (1, 2, 3, 4), tags=['flash'])],
                                                  'tags': ['effects', 'bogus'], 'reviewed': True})
    assert saved['reviewed'] and saved['tags'] == ['effects']
    doc = dataset.load('tree', root)
    assert doc['labels'][0]['bbox'] == [1., 2., 3., 4.] and doc['labels'][0]['tags'] == ['flash']
    assert doc['hints'] == [] and doc['mob_ids'] == ['0130100']          # 其他字段不被覆盖


def test_annotate_server_rejects_unknown_frames_and_bad_labels(server):
    base, _ = server
    for path in ('/api/frame?name=..%2Fx', '/img?name=missing', '/tpl?mob_id=..'):
        with pytest.raises(HTTPError) as err:
            _get(base + path)
        assert err.value.code == 404
    with pytest.raises(HTTPError) as err:
        _post(base + '/api/frame?name=tree', {'labels': [{'mob_id': 'a', 'bbox': [0, 0, -1, 5]}]})
    assert err.value.code == 400
