"""导航失败惩罚：被击退不罚、首次失败轻罚、过期清掉（10-31 实测 P19→P18 被击退后绕远路）。"""
from pathlib import Path
from types import SimpleNamespace

from src.motion.controller import EdgeResult, reached_then_lost
from src.motion.navigator import Navigator
from src.common.config import load_config
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.topology.planner import find_path

# 按测试配置取拓扑，不直接读磁盘缓存：实机用角色配置跑过后 topology.json 的内容会不同
_CFG = load_config()
GRAPH = load_or_build(Path('data/maps/200010111'), Physics.from_cfg(_CFG['physics']), BuildParams.from_cfg(_CFG['topology']))
JUMP_19_18 = next(e for e in GRAPH.edges if (e.source, e.target, e.action) == (19, 18, 'jump'))

# 20261031-185311 实测轨迹：落上 P18（x 116→138）约 0.5s，松着键被推回 P19
KNOCKED = [(9.524, 183.3, -369.0, 19, None, ''), (9.647, 180.8, -369.0, 19, None, 'left'),
           (9.769, 162.7, -369.0, 19, None, 'left'), (9.985, 136.0, -385.1, 19, None, 'left'),
           (10.106, 116.5, -449.7, 18, None, 'left'), (10.229, 105.7, -449.7, 18, None, ''),
           (10.353, 120.0, -465.8, 18, None, ''), (10.476, 137.6, -449.7, 18, None, ''),
           (10.597, 138.1, -433.5, 18, None, ''), (10.721, 153.0, -369.0, 19, None, ''),
           (10.842, 169.4, -369.0, 19, None, '')]


def test_knockback_is_recognised_from_the_live_trajectory():
    assert reached_then_lost(KNOCKED, 18)
    # 只在顶点附近误读到目标平台 0.2s（F28）不算到达过
    apex = [(0., 160., -369., 19, None, ''), (.1, 150., -440., 18, None, ''),
            (.2, 145., -445., 18, None, ''), (.3, 140., -420., 19, None, '')]
    assert not reached_then_lost(apex, 18)


def test_one_light_penalty_keeps_the_direct_jump():
    pen = Navigator.PENALTY_STEPS[0]
    plan = find_path(GRAPH, 19, 160., 18, 131.25, penalty=lambda e: pen if e is JUMP_19_18 else 0.)
    assert [s.edge.id for s in plan.steps] == [JUMP_19_18.id]


class FakeMotion:
    def __init__(self, results):
        self.graph, self.walk_speed, self.t = GRAPH, 131.25, 0.
        self.platform, self.results, self.executed = 19, list(results), []
        self.driver = SimpleNamespace(release_all=lambda: None)

    def clock(self): return self.t
    def reset_narrow_retries(self): pass
    def narrow_retries_remaining(self, edge): return None
    def walk_to_x(self, *a, **k): return True
    def _pose(self): return SimpleNamespace(platform_id=self.platform, rope_id=None, x=160.)

    def execute(self, edge):
        self.executed.append(edge.id)
        landed, knocked = self.results.pop(0)
        self.platform = landed
        return EdgeResult(landed == edge.target, edge.id, edge.action, landed, '', .5, [], knocked)


def test_knocked_back_retries_the_same_edge_without_penalty():
    motion = FakeMotion([(19, True), (18, False)])
    result = Navigator(motion).navigate(18)
    assert result.ok and motion.executed == [JUMP_19_18.id, JUMP_19_18.id]
    assert JUMP_19_18.id not in Navigator(motion).penalty


def test_penalty_grows_per_failure_and_expires():
    motion = FakeMotion([])
    nav = Navigator(motion)
    for expected in (5., 20., 50., 80.):
        nav._penalize(7)
        assert nav.penalty[7] == expected
    motion.t = Navigator.PENALTY_TTL_S + 1
    nav._expire_penalties()
    assert 7 not in nav.penalty
    nav._penalize(7)
    assert nav.penalty[7] == 5.


def test_explicit_failure_penalty_keeps_the_old_flat_rule():
    nav = Navigator(FakeMotion([]), failure_penalty=30.)
    nav._penalize(3); nav._penalize(3)
    assert nav.penalty[3] == 60.
