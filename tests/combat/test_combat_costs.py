"""M5耗时模型纯离线回归；不调用控制台或按键。"""
import json
from dataclasses import replace

import pytest

from src.common.config import load_config
from src.topology.model import Edge, TopologyGraph
from src.combat.costs import CostModel


def model(tmp_path=None, signature='a'):
    cfg = load_config()
    cfg['costs']['prior']['leg']=2.9  # 手算用例固定开销；实际默认先验由独立42腿验收锁定。
    cfg['physics']['walk_speed'] = 100
    edges = [Edge(1, 1, 2, 'jump', 'right', (100, 100), (200, 200), .15),
             Edge(2, 2, 3, 'climb_up', 'up', (250, 250), (250, 250), 4),
             Edge(3, 1, 4, 'jump', 'left', (-100, -100), (-200, -200), .15)]
    graph = TopologyGraph('test', {i: None for i in range(1, 6)}, [], [], edges)
    return CostModel(graph, cfg, tmp_path, signature), graph, cfg


def test_prior_hop_has_walk_and_action_but_no_leg_overhead():
    costs, _, _ = model()
    assert costs.predict_hop(None, 200) == 2
    assert costs.predict_hop('jump', 100, 1) == pytest.approx(4.1)
    assert costs.predict_hop('climb_up', 100, 2) == pytest.approx(7)
    assert costs.predict_hop('down_jump', 100) == 2
    assert costs.predict_hop('walk_off', 100) == 2


def test_leg_uses_m3_path_and_adds_fixed_overhead_once():
    costs, _, _ = model()
    assert costs.predict_leg(1, 0, 3, 300) == pytest.approx(14)
    assert costs.predict_leg(1, 0, 1, 100) == pytest.approx(3.9)
    assert costs.predict_leg(1, 0, 5, 0) is None


def test_action_ewma_updates_without_double_applying_edge_factor():
    costs, _, _ = model()
    before = costs.predict_hop('jump', 0, 1)
    costs.record_hop('jump', 1, before, before*2, True)
    assert costs.predict_hop('jump', 0, 1) == pytest.approx(3.1*1.2)
    assert costs.predict_hop('jump', 0, 3) == pytest.approx(3.1*1.2)


def test_edge_correction_activates_only_after_three_samples():
    costs, _, _ = model()
    for _ in range(3):
        p = costs.predict_hop('jump', 0, 1)
        costs.record_hop('jump', 1, p, 6.2, True)
    edge_prediction = costs.predict_hop('jump', 0, 1)
    p = costs.predict_hop('jump', 0, 3)
    costs.record_hop('jump', 3, p, 12.4, True)
    assert costs.predict_hop('jump', 0, 1) == pytest.approx(edge_prediction)
    assert costs.predict_hop('jump', 0, 3) > edge_prediction


@pytest.mark.parametrize('actual', [.1, 10])
def test_failed_censored_sample_never_lowers_prediction(actual):
    costs, _, _ = model()
    p = costs.predict_hop('jump', 0, 1)
    costs.record_hop('jump', 1, p, actual, False)
    assert costs.predict_hop('jump', 0, 1) >= p


def test_atomic_save_roundtrip_and_signature_invalidation(tmp_path):
    path = tmp_path/'costs.json'
    costs, _, _ = model(path)
    costs.record_hop('jump', 1, 3.1, 6.2, True)
    costs.save()
    assert model(path)[0].predict_hop('jump', 0, 1) == pytest.approx(3.72)
    assert model(path, 'b')[0].predict_hop('jump', 0, 1) == 3.1
    assert json.loads(path.read_text(encoding='utf-8'))['signature']
    assert len(list(tmp_path.iterdir())) == 1


def test_changed_graph_and_priors_invalidate_even_same_external_signature(tmp_path):
    path = tmp_path/'costs.json'
    costs, graph, cfg = model(path)
    costs.record_hop('jump', 1, 3.1, 6.2, True)
    costs.save()
    graph.edges[0] = replace(graph.edges[0], cost=1)
    assert CostModel(graph, cfg, path, 'a').predict_hop('jump', 0, 1) == 3.1
    cfg['costs']['prior']['jump'] = 4
    assert CostModel(graph, cfg, path, 'a').predict_hop('jump', 0, 1) == 4


def test_atomic_replace_failure_keeps_previous_json_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path/'costs.json'
    costs, _, _ = model(path)
    costs.save()
    original = path.read_bytes()
    costs.record_hop('jump', 1, 3.1, 6.2, True)
    def fail(*args):
        raise OSError('replace blocked')
    monkeypatch.setattr('src.combat.costs.os.replace', fail)
    with pytest.raises(OSError):
        costs.save()
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('payload', ['broken', '{"version":1,"signature":"a","actions":{}}'])
def test_broken_or_partial_cache_keeps_prior(tmp_path, payload):
    path = tmp_path/'costs.json'
    path.write_text(payload, encoding='utf-8')
    assert model(path)[0].predict_hop('jump', 0, 1) == 3.1


@pytest.mark.parametrize('predicted,actual', [(0, 1), (float('nan'), 1), (1, float('inf')), (1, -1)])
def test_invalid_samples_do_not_poison_model(predicted, actual):
    costs, _, _ = model()
    costs.record_hop('jump', 1, predicted, actual, True)
    assert costs.predict_hop('jump', 0, 1) == 3.1


def test_no_disk_path_requires_no_clock_or_io():
    costs, _, _ = model()
    costs.record_hop(None, None, 2, 4, True)
    costs.save()
    assert costs.predict_hop(None, 200) == pytest.approx(2.4)


def test_failed_edge_sample_does_not_reduce_shared_action_model():
    costs, _, _ = model()
    for _ in range(3):
        costs.record_hop('jump', 1, costs.predict_hop('jump', 0, 1), 3.1, True)
    costs.record_hop('jump', 3, 3.1, 31, True)
    before = costs.predict_hop('jump', 0, 3)
    costs.record_hop('jump', 1, 3.1, .1, False)
    assert costs.predict_hop('jump', 0, 3) >= before


def test_third_failed_sample_cannot_activate_smaller_edge_budget():
    costs, _, _ = model()
    costs.record_hop('jump', 3, 3.1, 6.2, True)
    for _ in range(3):
        p = costs.predict_hop('jump', 0, 1)
        costs.record_hop('jump', 1, p, .1, False)
        assert costs.predict_hop('jump', 0, 1) >= p


# 第十一轮未超时42腿，起止点为同轮静态锚点，不冒充实际发起Pose。
REAL_LEGS = [(39, -2490.0, 39, -2655.0, 3.885072000033688), (39, -2655.0, 39, -2335.0, 2.2318654999835417), (39, -2335.0, 39, -2015.0, 3.302815000002738), (12, -1498.0, 12, -1712.0, 3.0754393999814056), (12, -1712.0, 12, -1927.0, 2.6796176999923773), (12, -1927.0, 12, -2121.0, 2.275915000005625), (12, -2121.0, 22, -2054.5, 4.126723500026856), (22, -2054.5, 22, -1831.0, 2.4480611999752), (22, -1831.0, 22, -1600.0, 2.8465762000414543), (22, -1600.0, 16, -1442, 10.18212150002364), (16, -1442, 16, -1949.0, 3.4839152000495233), (25, -455, 25, -251.0, 0.20424869999988005), (25, -251.0, 25, -71.0, 2.2569593000225723), (25, -71.0, 25, -375, 3.2916487000184134), (25, -375, 28, -653.623695, 3.648035100020934), (28, -653.623695, 30, -743, 4.49864120001439), (30, -743, 39, -872.623695, 3.687086099991575), (39, -872.623695, 39, -1192.623695, 3.2745828999904916), (39, -1192.623695, 39, -1512.623695, 3.262446300010197), (39, -1512.623695, 38, -1710.6591483633092, 12.91965989995515), (38, -1710.6591483633092, 22, -1510.512223888889, 7.713728800008539), (22, -1510.512223888889, 20, -1709.9585635858587, 7.359241700032726), (20, -1709.9585635858587, 16, -1508.0258877777778, 5.731371800007764), (4, -1304.0, 13, -1171.0, 7.170692899962887), (13, -1171.0, 15, -1749, 6.170090600033291), (15, -1749, 20, -1574.0, 6.991839700029232), (20, -1574.0, 23, -1386.0, 7.146181899996009), (23, -1386.0, 38, -1591.0, 3.09027819999028), (38, -1591.0, 50, -2674.0, 12.931716299965046), (50, -2674.0, 50, -2409.0, 10.675092199991923), (50, -2409.0, 50, -2159.0, 2.8515719000133686), (50, -2159.0, 50, -1949.0, 7.21695449994877), (50, -1949.0, 50, -1643.5, 3.3018841999582946), (50, -1643.5, 50, -1341.5, 10.188207899976987), (50, -1341.5, 50, -1139.0, 2.4639955000020564), (50, -1139.0, 50, -531.0, 5.7095330999582075), (50, -531.0, 50, -352.0, 12.527294400031678), (50, -352.0, 50, -174.0, 2.6866843000170775), (50, -174.0, 50, -3.0, 2.250651900016237), (50, -3.0, 39, -906.0, 9.821221399994101), (39, -906.0, 39, -1240.0, 2.276177199964877), (39, -1240.0, 39, -1374, 2.08675509999739)]

def test_real_replay_prior_calculation_preserves_failed_acceptance_evidence():
    from pathlib import Path
    from statistics import mean, median
    from src.topology.builder import build_graph, Physics, BuildParams
    cfg = load_config()
    cfg['costs']['prior'] = dict(walk_factor=1.0, jump=3.1, down_jump=1.0,
                               walk_off=1.0, climb_extra=2.0, leg=2.9)
    doc = json.loads(Path('data/maps/103010000/map.json').read_text(encoding='utf-8'))
    graph = build_graph(doc, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    costs = CostModel(graph, cfg)
    predictions = [costs.predict_leg(*row[:4]) for row in REAL_LEGS]
    mae = mean(abs(row[4]-pred) for row,pred in zip(REAL_LEGS,predictions))
    ratio = median(row[4]/pred for row,pred in zip(REAL_LEGS,predictions))
    assert len(predictions) == 42 and all(p > 0 for p in predictions)
    # 历史半隐式积分基线为2.330695/.670512；客户端积分改变采样落点，
    # 毫秒级差异不应覆盖“旧先验未达标”的验收结论。
    assert mae == pytest.approx(2.330695267966482, abs=.01)
    assert ratio == pytest.approx(.6705120174076012, abs=.01)
    # 这是原指定先验的失败证据；测试通过只证明回放计算一致。
    target_passed = mae <= 2.0 and .85 <= ratio <= 1.2
    assert target_passed is False


def test_approved_leg_prior_meets_real_forty_two_leg_acceptance():
    from pathlib import Path
    from statistics import mean,median
    from src.topology.builder import build_graph,Physics,BuildParams
    cfg=load_config()
    doc=json.loads(Path('data/maps/103010000/map.json').read_text(encoding='utf-8'))
    graph=build_graph(doc,Physics.from_cfg(cfg['physics']),BuildParams.from_cfg(cfg['topology']))
    costs=CostModel(graph,cfg)
    predictions=[costs.predict_leg(*r[:4]) for r in REAL_LEGS]
    assert mean(abs(r[4]-p) for r,p in zip(REAL_LEGS,predictions))<=2.0
    assert .85<=median(r[4]/p for r,p in zip(REAL_LEGS,predictions))<=1.2
