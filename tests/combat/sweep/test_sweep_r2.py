"""R2受控对照不得因首段学习或风险记录改变第二段路线。"""
from types import SimpleNamespace
import yaml

from src.common.config import ROOT, load_config, deep_merge
from src.combat.loop import CombatLoop
from tests.combat.test_combat_sites import real_map


def test_r2_profiles_ignore_cost_and_hazard_changes_between_legs(tmp_path, monkeypatch):
    doc, graph, _ = real_map()
    def forbidden(*args, **kwargs):
        raise AssertionError('R2不能加载会话间变化的成本或风险表')
    monkeypatch.setattr('src.combat.control.sweep.CostModel', forbidden)
    monkeypatch.setattr('src.combat.sweep.hazards.HazardStore', forbidden)
    routes = []
    for name in ('r2_main_only', 'r2_tower_every_lap'):
        override = yaml.safe_load((ROOT/f'config/experiments/{name}.yaml').read_text(encoding='utf-8'))
        cfg = deep_merge(load_config(), override)
        session = SimpleNamespace(cfg=cfg, map_doc=doc,
            core=SimpleNamespace(motion=SimpleNamespace(graph=graph), runtime=tmp_path))
        _, route, costs = CombatLoop._prepare_sweep(session)
        assert costs is None and route.hazard_store is None
        routes.append(route)
        # 即使首段之后外部写入新成本，第二段也不得读取。
        (tmp_path/'combat'/'nav_costs.json').write_text('{changed}', encoding='utf-8')
    assert routes[0].main == routes[1].main
    assert routes[0].tower == routes[1].tower
    assert routes[0].plan.T_main == routes[1].plan.T_main
