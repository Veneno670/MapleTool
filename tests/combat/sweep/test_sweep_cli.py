"""离线报告必须区分出生坐标覆盖和游走区有效覆盖。"""
import json
from types import SimpleNamespace

from scripts import sweep_plan


def test_evaluation_exposes_effective_metrics(tmp_path):
    from tests.combat.test_combat_sites import real_map
    doc, _, _ = real_map()
    directory = tmp_path / doc['map_id']
    directory.mkdir()
    (directory/'map.json').write_text(json.dumps(doc), encoding='utf-8')
    cfg = sweep_plan.load_config()
    args = SimpleNamespace(maps_dir=tmp_path, static_costs=True,
                           cache_dir=tmp_path/'cache', rebuild=True)
    result = sweep_plan.evaluate(doc['map_id'], cfg, args)
    assert 0 < result['e_main'] <= result['e_total'] <= result['e_reachable'] <= result['spawns']
    assert result['main_coverage_met'] is True
    assert result['backbone_calibrated'] is False
    assert result['main_rate'] > 0
    assert result['e_max'] >= result['e_max_retained'] >= result['e_total']
    assert result['static_coverage_met'] and result['effective_coverage_met']
    assert result['excluded_spawns']


def test_markdown_report_labels_static_and_effective_counts(tmp_path, monkeypatch):
    result = dict(main_static=24, total_static=44, e_main=20.8, e_total=37., e_reachable=37.6,
                  e_max=37.6, e_max_retained=37., static_coverage_met=True, effective_coverage_met=True,
                  main_coverage_met=True, backbone_calibrated=False, main_rate=.2,
                  main_lap_est_s=58., tower_est_s=80., unreachable_groups=[], dropped=[])
    monkeypatch.setattr(sweep_plan, 'evaluate', lambda *args: result)
    assert sweep_plan.main(['103010000', '--report', '--output', str(tmp_path)]) == 0
    report = (tmp_path/'summary.md').read_text(encoding='utf-8')
    assert '静态' in report and '有效E' in report and 'E_max' in report
    assert '37.6' in report


def test_cli_respects_offline_cost_profile(tmp_path, monkeypatch):
    from tests.combat.test_combat_sites import real_map
    doc, graph, cfg = real_map()
    directory = tmp_path/doc['map_id']
    directory.mkdir()
    (directory/'map.json').write_text(json.dumps(doc), encoding='utf-8')
    cfg['sweep']['online_costs'] = False
    def forbidden(*args, **kwargs):
        raise AssertionError('离线R2预生成不能加载在线成本')
    monkeypatch.setattr(sweep_plan, 'CostModel', forbidden)
    args = SimpleNamespace(maps_dir=tmp_path, static_costs=False,
                           cache_dir=tmp_path/'cache', rebuild=True)
    assert sweep_plan.evaluate(doc['map_id'], cfg, args)['static_coverage_met']
