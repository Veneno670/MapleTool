import copy

import pytest
import yaml

from src.common import performance
from src.common.config import load_config


def test_top_tier_changes_nothing_and_is_the_default():
    cfg = load_config()
    assert performance.tier_id(cfg) == 1
    before = copy.deepcopy(cfg)
    assert performance.apply_tier(cfg) == 1
    assert cfg == before
    assert cfg['vision']['fps'] == 30 and cfg['anticheat']['yolo_device'] == 'auto'


def test_each_lower_tier_only_slows_things_down():
    base = load_config()
    previous = [performance._lookup(base, path) for path, _, _ in performance.RATE_FIELDS]
    assert previous == [performance.DEFAULT_RATES[path] for path, _, _ in performance.RATE_FIELDS]
    for tier in performance.TIERS[1:]:
        cfg = copy.deepcopy(base)
        cfg['performance'] = {'tier': tier['id']}
        assert performance.apply_tier(cfg) == tier['id']
        rates = [performance._lookup(cfg, path) for path, _, _ in performance.RATE_FIELDS]
        assert all(new < old for new, old in zip(rates, previous)), tier['name']
        # 人物识别要用同一帧的小地图定位：定位不能比人物识别慢；怪物识别不比跟踪快
        assert cfg['vision']['fps'] >= cfg['perception']['tracking_fps'] >= cfg['perception']['fps']
        # 档位不碰识别内容
        assert cfg['perception']['mobs'] == base['perception']['mobs']
        assert cfg['perception']['self_tracking'] == base['perception']['self_tracking']
        previous = rates
    lowest = copy.deepcopy(base); lowest['performance'] = {'tier': 5}
    performance.apply_tier(lowest)
    assert lowest['diagnostics']['mob_tracks'] is False and lowest['diagnostics']['minimap_evidence']['enabled'] is False
    # 异常录像的开关在「配置」页、会存进角色配置：档位只降帧率，不能替用户关掉（否则切回高档也回不来）
    assert lowest['diagnostics']['motion_video']['enabled'] == base['diagnostics']['motion_video']['enabled']
    assert lowest['diagnostics']['motion_video']['fps'] == 3
    assert lowest['diagnostics']['motion_video']['pre_s'] == base['diagnostics']['motion_video']['pre_s']


def test_tier_overrides_only_touch_keys_that_exist_in_the_default_config():
    """档位表里写错键名不会报错、只会悄悄不生效，所以在这里拦住。"""
    base = load_config()

    def check(overrides, node, where):
        for key, value in overrides.items():
            assert key in node, f'{where}.{key} 不在 default.yaml 里'
            if isinstance(value, dict):
                check(value, node[key], f'{where}.{key}')
    for tier in performance.TIERS:
        check(tier['overrides'], base, f"档位{tier['id']}")


@pytest.mark.parametrize('value', [0, 6, '3', True, 2.0, None])
def test_unknown_tier_is_rejected(value):
    with pytest.raises(ValueError, match='performance.tier'):
        performance.tier_id({'performance': {'tier': value}})


def test_tier_table_rows_for_the_panel():
    rows = performance.tier_table(load_config())
    assert [row['id'] for row in rows] == [1, 2, 3, 4, 5]
    assert rows[0]['rates'] == [12, 30, 30, 15] and rows[3]['rates'] == [6, 15, 18, 6]
    assert performance.tier_table({})[0]['rates'] == [12, 30, 30, 15]     # 拿不到配置时用默认值显示


def test_selected_tier_in_local_yaml_is_applied_on_load(tmp_path):
    from src.common.config import CONFIG_DIR
    (tmp_path/'default.yaml').write_bytes((CONFIG_DIR/'default.yaml').read_bytes())
    (tmp_path/'local.yaml').write_text(yaml.safe_dump({'performance': {'tier': 4}, 'perception': {'fps': 11}}),
                                       encoding='utf-8')
    cfg = load_config(tmp_path)
    assert cfg['perception']['fps'] == 6 and cfg['perception']['tracking_fps'] == 15     # 同名项以档位为准
    assert cfg['vision']['fps'] == 18 and cfg['preview']['fps'] == 6
    (tmp_path/'local.yaml').write_text(yaml.safe_dump({'performance': {'tier': 9}}), encoding='utf-8')
    with pytest.raises(ValueError, match='performance.tier'):
        load_config(tmp_path)


def test_yolo_device_value_is_validated():
    assert performance.yolo_device({}) == 'auto'
    assert performance.yolo_device({'anticheat': {'yolo_device': 'CUDA'}}) == 'cuda'
    with pytest.raises(ValueError, match='yolo_device'):
        performance.yolo_device({'anticheat': {'yolo_device': 'nvidia'}})
