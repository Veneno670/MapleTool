"""双飞斩这类梯形射程：目录提取、命中判定、同帧标注顶点、追怪拉开距离；不发键、不读画面。"""
from types import SimpleNamespace
import json

import pytest

from src.bundle_parser.skill_catalog import skill_rows
from src.common.skills import (attack_bounds, attack_polygon, hit_bounds, intersects, near_gap,
                               wz_runtime_skill)
from src.perception.attack import evaluate_attack


def rogue_node():
    keen = {str(i): {'hs': f'h{i}', 'range': 25*i} for i in range(1, 9)}
    lucky = {str(i): {'hs': f'h{i}', 'mpCon': 8, 'damage': 58, 'bulletCount': 2} for i in range(1, 21)}
    haste = {'20': {'mpCon': 30, 'speed': 40, 'jump': 20, 'time': 200,
                    'lt': {'x': -300, 'y': -200}, 'rb': {'x': 300, 'y': 200}}}
    return {'skill': {'4000001': {'level': keen}, '4001344': {'level': lucky},
                      '4101004': {'level': haste}}}


def lucky_row():
    rows = {r['skill_id']: r for r in skill_rows(400, rogue_node(), {'4001344': {'Name': '双飞斩'}})}
    return rows


def lucky_skill():
    return wz_runtime_skill(lucky_row()[4001344])


def test_catalog_gives_lucky_seven_the_full_meowdb_range():
    rows = lucky_row()
    row = rows[4001344]
    # WZ 朝左坐标：远程暗器满级 +200 → 最远 400；最远段脚上 124 / 脚下 68，近端 65px 处半高 12.25
    assert row['range'] == {'lt': [-400, -124], 'rb': [-65, 68]}
    assert row['taper'] == {'near_top': -40.25, 'near_bottom': -15.75}
    assert row['range_source'] == 'meowdb' and row['attack'] and row['level'] == 20
    assert '400' in row['range_note']
    # 被动、增益不是主攻技能：远程暗器没有范围，轻功有范围但不是攻击
    assert rows[4000001]['range'] is None
    assert rows[4101004]['range'] and not rows[4101004]['attack']


def test_runtime_skill_faces_and_tapers():
    skill = lucky_skill()
    assert skill['needs_facing'] and skill['range'] == {'lt': [65, -124], 'rb': [400, 68]}
    assert skill['range_source'] == 'meowdb' and skill['taper']['near_top'] == -40.25
    right, left = attack_bounds(skill, 'right'), attack_bounds(skill, 'left')
    assert tuple(right) == (65, -124, 400, 68) and tuple(left) == (-400, -124, -65, 68)
    assert near_gap(skill) == 65
    # 两个朝向的梯形互为镜像：近端窄、远端宽
    assert attack_polygon(right) == ((65, -40.25), (400, -124), (400, 68), (65, -15.75))
    assert attack_polygon(left) == ((-400, -124), (-65, -40.25), (-65, -15.75), (-400, 68))


@pytest.mark.parametrize('center,y,expected', [
    (30, -51, False),      # 贴身：身体够不到身前 65px
    (110, -51, True),      # 同一层，近处
    (110, -160, False),    # 近处但高出一截：梯形近端很窄
    (380, -160, True),     # 同样高度、远处：梯形远端够得到
    (440, -51, False),     # 超出 400
])
def test_taper_hit_test(center, y, expected):
    skill = lucky_skill()
    box = (center-31, y, 62, 51)
    assert intersects(box, attack_bounds(skill, 'right'), 0, 0) is expected
    mirrored = (-center-31, y, 62, 51)
    assert intersects(mirrored, attack_bounds(skill, 'left'), 0, 0) is expected
    assert not intersects(mirrored, attack_bounds(skill, 'right'), 0, 0)


def test_position_error_shrinks_the_taper_too():
    skill = lucky_skill()
    box = (380-31, -160, 62, 51)      # 远端上沿附近：脚上 124，身体底边在 -109
    assert intersects(box, hit_bounds(skill, 'right'), 0, 0)
    tight = hit_bounds(skill, 'right', (0, 20))
    assert tight.taper is not None and not intersects(box, tight, 0, 0)


def test_rectangle_skills_unchanged():
    box = {'lt': [-170, -70], 'rb': [170, 70]}
    skill = dict(range=box, origin_offset=[0, 0], needs_facing=False)
    bounds = attack_bounds(skill)
    assert bounds.taper is None and tuple(bounds) == (-170, -70, 170, 70)
    assert attack_polygon(bounds) == ((-170, -70), (170, -70), (170, 70), (-170, 70))
    assert near_gap(skill) == 0


def test_attack_view_polygon_follows_facing():
    skill = lucky_skill()
    near = SimpleNamespace(world=(1030, 500), world_bbox=(999, 449, 62, 51), fresh=True, track_id=1)
    far = SimpleNamespace(world=(1200, 500), world_bbox=(1169, 449, 62, 51), fresh=True, track_id=2)
    view = evaluate_attack((1000, 500), [near, far], skill, 'right')
    assert view.in_range == (2,)
    assert view.polygon_world == ((1065, 459.75), (1400, 376), (1400, 568), (1065, 484.25))
    left = evaluate_attack((1000, 500), [near, far], skill, 'left')
    assert left.in_range == () and left.polygon_world[0] == (600, 376)
    json.dumps(view.brief())


def test_chase_steps_away_from_a_mob_inside_the_near_gap():
    from src.combat.chase import plan_chase
    from src.common.config import load_config
    cfg = load_config()
    cfg['skills']['wz_4001344'] = lucky_skill()
    cfg['combat']['skill'] = 'wz_4001344'
    platform = SimpleNamespace(surface_y_at=lambda x: 500.)
    mob = dict(track_id=7, world=(1030, 500), world_bbox=(999, 449, 62, 51), fresh=True,
               in_range=False, action='move', attack_ready=True)
    perception = {'pose': {'ok': True, 'x': 1000, 'feet_y': 500}, 'mobs': [mob], 'age_s': 0,
                  'stale': False, 'error': ''}
    plan, reason = plan_chase(perception, platform, (0, 3000), cfg, now=10.)
    assert reason == 'ok' and abs(plan.goal_x-1000) >= cfg['combat'].get('chase', {}).get('min_walk_px', 60)
    assert abs(plan.goal_x-1030) >= 65


def test_frozen_hurt_mob_ignores_residual_incoming_velocity():
    """12-07 200010300 实测：冰冻残怪被冰咆哮推到框外 11~40px，不应因冻结前残留朝向玩家的速度被判 incoming 干等。"""
    from src.combat.chase import plan_chase
    from src.common.config import load_config
    cfg = load_config()
    platform = SimpleNamespace(surface_y_at=lambda x: 83.)
    # 雷电术半宽 170，怪在 x=405（离 x=200 的玩家 gap=35px），残留速度 vx=-80（朝玩家）
    mob = dict(track_id=96, world=(405., 83.), world_bbox=(375., 10., 60., 73.), fresh=True,
               in_range=False, action='stand', attack_ready=True, first_seen=5.0, velocity=(-80.0, 0.0))
    perception = {'pose': {'ok': True, 'x': 200., 'feet_y': 83.}, 'mobs': [mob], 'age_s': 0.,
                  'stale': False, 'error': ''}
    # 未受伤满血怪：正朝玩家走来，返回 incoming 原地等
    plan_fresh, reason_fresh = plan_chase(perception, platform, (0., 1000.), cfg, now=10., near_ok=False)
    assert plan_fresh is None and reason_fresh == 'incoming'
    # 已受伤冰冻残怪（hurt={96}）：忽略残留 incoming 与 near 等待，按 hurt_min_walk_px 立即贴近补刀
    plan_hurt, reason_hurt = plan_chase(perception, platform, (0., 1000.), cfg, now=10.,
                                        near_ok=False, hurt=frozenset({96}))
    assert reason_hurt == 'ok' and plan_hurt is not None and plan_hurt.hurt == 1
