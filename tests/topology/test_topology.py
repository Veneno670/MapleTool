"""在合成小地图上验证平台聚类、动作边与寻路。

    地面 G: y=500, x∈[0,1000]（两段相连，中间一段是斜坡）
    平台 A: y=440, x∈[100,300]   —— 比地面高 60，可助跑跳上去（跳高≈77）
    平台 B: y=300, x∈[600,800]   —— 比地面高 200，只能靠绳子：绳 x=700, y∈[300,480]
    墙 W:   x=1000, y∈[300,500]  —— 地面右端接向上的墙，不能走出
"""

from src.common.config import derive_physics
from src.topology.builder import BuildParams, Physics, build_graph
from src.topology.cache import from_dict, to_dict
from src.topology.planner import find_path, landing_x

# 客户端快照 + 100% 移动/跳跃：walk_speed=125、jump_vy0=-555、g=2000、下落上限 670
PHYS = Physics.from_cfg(derive_physics(dict(speed_percent=100, jump_percent=100,
                                            climb_speed=100, rope_reach=30)))
PARAMS = BuildParams(sample_step=8, edge_margin=10, min_drop=10, min_trigger_width=10,
                     land_margin=12, edge_land_penalty=3.0,
                     max_down_jump_drop=600,
                     sim_dt=1 / 120, max_air_time=3.0, cost_jump=0.15, cost_down_jump=0.35,
                     cost_walk_off=0.1, cost_climb=0.8)


def fh(i, x1, y1, x2, y2, prev=0, nxt=0):
    return {"id": i, "layer": 0, "group": 0, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "prev": prev, "next": nxt}


DOC = {
    "map_id": "000000001",
    "footholds": [
        fh(1, 0, 500, 500, 500, 0, 2), fh(2, 500, 500, 1000, 500, 1, 3),
        fh(3, 1000, 500, 1000, 300, 2, 0),            # 向上的墙
        fh(4, 100, 440, 300, 440), fh(5, 600, 300, 800, 300),
    ],
    "ladderRopes": [{"id": 1, "l": 0, "uf": 1, "x": 700, "y1": 300, "y2": 480}],
}


def graph():
    return build_graph(DOC, PHYS, PARAMS)


def test_platforms_cluster_and_walls():
    g = graph()
    assert len(g.platforms) == 3 and len(g.walls) == 1
    ground = g.locate(500, 500)
    assert ground.x_min == 0 and ground.x_max == 1000
    assert g.locate(200, 445).surface_y_at(200) == 440


def test_edges_are_physically_sensible():
    g = graph()
    ground, a, b = g.locate(50, 500).id, g.locate(200, 440).id, g.locate(700, 300).id
    kinds = {(e.source, e.target, e.action) for e in g.edges}
    assert (ground, a, "jump") in kinds          # 跳上 60px 平台
    assert (ground, b, "jump") not in kinds      # 200px 跳不上去
    assert (ground, b, "climb_up") in kinds and (b, ground, "climb_down") in kinds
    assert (a, ground, "down_jump") in kinds and (a, ground, "walk_off") in kinds
    # 地面右端是向上的墙：不能向右走出
    assert not any(e.source == ground and e.action == "walk_off" and e.direction == "right"
                   for e in g.edges)


def test_planner_prefers_rope_and_walks_to_trigger():
    g = graph()
    ground, b = g.locate(50, 500).id, g.locate(700, 300).id
    plan = find_path(g, ground, 100, b, PHYS.walk_speed)
    assert [s.edge.action for s in plan.steps] == ["climb_up"]
    assert plan.steps[0].walk_to_x == 700 and plan.rope_count == 1
    assert find_path(g, b, 700, ground, PHYS.walk_speed).steps[0].edge.target == ground


def test_landing_shifts_with_takeoff():
    g = graph()
    e = next(e for e in g.edges if e.action == "jump" and e.direction == "right")
    lo, hi = landing_x(e, e.takeoff[0]), landing_x(e, e.takeoff[1])
    assert lo <= hi and e.landing[0] <= lo and hi <= e.landing[1]


def test_cache_roundtrip():
    g = graph()
    g2 = from_dict(to_dict(g))
    assert len(g2.edges) == len(g.edges) and g2.edges[0] == g.edges[0]
    assert g2.platforms[1].surface_y_at(10) == g.platforms[1].surface_y_at(10)


def test_dead_end_platform_is_not_a_target():
    doc = {**DOC, "footholds": DOC["footholds"] + [fh(9, 400, 900, 420, 900)]}  # 地面下方孤立小段
    g = build_graph(doc, PHYS, PARAMS)
    sink = g.locate(410, 900).id
    assert not any(e.target == sink for e in g.edges)
