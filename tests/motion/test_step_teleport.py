"""瞬移上一级台阶（11-26）：200000000 P71→P69 实测 16/16 爬上 60px 的墙；200010111 P20 只有最右侧能瞬移上 P19，
落点要连上两级（120px）到 P18 时游戏不让瞬移。导航时临时加这些边，不改拓扑文件。"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from src.common.config import load_config
from src.motion.controller import MotionController
from src.motion.base import EdgeResult, MotionParams
from src.motion.navigator import Navigator
from src.motion.step_teleport import StepTeleportParams, step_edges, with_step_edges
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build

_CFG = load_config()
GRAPH = load_or_build(Path('data/maps/200010111'), Physics.from_cfg(_CFG['physics']),
                      BuildParams.from_cfg(_CFG['topology']))
SKY = load_or_build(Path('data/maps/200000000'), Physics.from_cfg(_CFG['physics']),
                    BuildParams.from_cfg(_CFG['topology']))
MP = MotionParams.from_cfg(_CFG['motion'])
SP = StepTeleportParams(fall_margin_px=MP.teleport_fall_margin_px, edge_margin_px=MP.edge_margin,
                        landing_margin_px=MP.teleport_step_margin_px, max_rise_px=MP.teleport_step_rise_px)


def edge(graph, source, target):
    return next(e for e in step_edges(graph, SP) if (e.source, e.target) == (source, target))


def test_p19_teleports_onto_p18_from_anywhere_and_p20_only_from_its_right_end():
    e19 = edge(GRAPH, 19, 18)
    assert e19.direction == 'left' and e19.takeoff == (130, 220) and e19.landing == (-20, 70)
    e20 = edge(GRAPH, 20, 19)
    assert e20.direction == 'left' and e20.takeoff == (300, 310) and e20.landing == (150, 160)
    # 落点只能比起点高一级：没有 P20→P18（两级 120px），也没有朝下的瞬移边
    pairs = {(e.source, e.target) for e in step_edges(GRAPH, SP)}
    assert (20, 18) not in pairs and (18, 19) not in pairs and (19, 20) not in pairs


def test_measured_staircase_on_the_sky_city_map():
    e = edge(SKY, 71, 69)
    assert e.direction == 'right' and e.takeoff == (1310, 1400)    # 实测离墙 10–70px 全部成功


def test_rise_limit_drops_steps_higher_than_one_level():
    assert not step_edges(GRAPH, replace(SP, max_rise_px=30))


def test_graph_copy_keeps_the_saved_topology_untouched():
    before = list(GRAPH.edges)
    extended = with_step_edges(GRAPH, SP)
    assert GRAPH.edges == before and len(extended.edges) > len(before)
    assert extended.platforms is GRAPH.platforms
    assert not {e.id for e in GRAPH.edges} & {e.id for e in extended.edges[len(before):]}


def controller(**over):
    mc = MotionController.__new__(MotionController)
    mc.graph, mc.p = GRAPH, replace(MP, teleport=1, **over)
    mc.driver = SimpleNamespace(keymap={'teleport': 'SPACE'})
    return mc


def test_never_walk_toward_the_p20_fall_edge_just_to_teleport():
    mc, e20 = controller(), edge(GRAPH, 20, 19)
    assert mc.step_teleport_unsafe(e20, 250)          # 要往右走到掉 P22 的边上：不用
    assert not mc.step_teleport_unsafe(e20, 305)      # 已经被打到最右侧：直接瞬移上 P19
    e19 = edge(GRAPH, 19, 18)
    assert not any(mc.step_teleport_unsafe(e19, x) for x in (131, 175, 219))


def test_params_follow_the_teleport_switches():
    assert controller().step_teleport_params() is not None
    assert controller(teleport_step=0).step_teleport_params() is None
    mc = controller()
    mc.driver = SimpleNamespace(keymap={})
    assert mc.step_teleport_params() is None


class FakeMotion:
    """导航用：执行一条边就落到目标平台的落点中间。"""

    def __init__(self, platform, x, teleport=True):
        self.graph, self.walk_speed, self.t = GRAPH, 131.25, 0.
        self.platform, self.x, self.executed = platform, x, []
        self.driver = SimpleNamespace(release_all=lambda: None)
        self.real = controller(teleport_step=1 if teleport else 0)

    def clock(self): return self.t
    def reset_narrow_retries(self): pass
    def narrow_retries_remaining(self, edge): return None
    def walk_to_x(self, *a, **k): return True
    def _pose(self): return SimpleNamespace(platform_id=self.platform, rope_id=None, x=self.x)
    def step_teleport_params(self): return self.real.step_teleport_params()
    def step_teleport_unsafe(self, e, x): return self.real.step_teleport_unsafe(e, x)

    def execute(self, e):
        self.executed.append((e.source, e.target, e.action))
        self.platform, self.x = e.target, sum(e.landing) / 2
        return EdgeResult(True, e.id, e.action, e.target, '', .3, [], False)


def test_navigation_from_p19_teleports_back_onto_p18():
    motion = FakeMotion(19, 190)
    assert Navigator(motion).navigate(18).ok
    assert motion.executed == [(19, 18, 'teleport')]


def test_navigation_from_p20_right_end_teleports_twice():
    motion = FakeMotion(20, 305)
    assert Navigator(motion).navigate(18).ok
    assert motion.executed == [(20, 19, 'teleport'), (19, 18, 'teleport')]


def test_navigation_from_p20_middle_jumps_to_p19_then_teleports():
    motion = FakeMotion(20, 255)
    assert Navigator(motion).navigate(18).ok
    assert motion.executed == [(20, 19, 'jump'), (19, 18, 'teleport')]


def test_without_teleport_navigation_is_unchanged():
    motion = FakeMotion(20, 305, teleport=False)
    assert Navigator(motion).navigate(18).ok
    assert all(a != 'teleport' for *_, a in motion.executed)


class StepWorld:
    """_teleport_step 的最小环境：瞬移键成功就落到目标平台。"""

    def __init__(self, x, jumped=True):
        self.t, self.x, self.platform, self.jumped, self.walked = 0., x, 20, jumped, []


def stepper(world, **over):
    mc = controller(**over)
    mc.clock = lambda: world.t
    mc._last_teleport, mc._teleport_gap_s = -10., .9
    mc._pose = lambda: SimpleNamespace(platform_id=world.platform, rope_id=None, x=world.x, t=world.t)

    def tick():
        world.t += .05
    mc._tick = tick

    def walk(x, **k):
        world.walked.append(x)
        world.x = x
        return True
    mc.walk_to_x = walk

    def toward(pose, target):
        if world.jumped:
            world.platform, world.x = 19, pose.x - 150
        return world.jumped
    mc.teleport_toward = toward
    mc.wait_landing = lambda timeout=None, **k: world.platform
    return mc


def test_teleport_step_from_inside_the_takeoff_range():
    world = StepWorld(305)
    landed, reason = stepper(world)._teleport_step(edge(GRAPH, 20, 19))
    assert landed == 19 and reason == '' and not world.walked


def test_teleport_step_waits_for_the_gap_and_reports_a_swallowed_key():
    world = StepWorld(305, jumped=False)
    mc = stepper(world)
    mc._last_teleport = 0.
    landed, reason = mc._teleport_step(edge(GRAPH, 20, 19))
    assert world.t >= .9 and landed == 20 and reason == '瞬移未见跳变'


def test_teleport_step_walks_into_the_takeoff_range_first():
    world = StepWorld(140)
    world.platform = 19
    e = replace(edge(GRAPH, 19, 18), takeoff=(160., 220.))
    mc = stepper(world)
    mc.teleport_toward = lambda pose, target: (setattr(world, 'platform', 18), setattr(world, 'x', pose.x - 150), True)[-1]
    landed, reason = mc._teleport_step(e)
    assert world.walked == [160.] and landed == 18 and reason == ''
