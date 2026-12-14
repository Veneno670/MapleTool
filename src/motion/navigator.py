"""平台导航：观察 → 规划 → 执行一条边 → 验证 → 失败则给该边加惩罚并重新规划（设计 05 §2.2/§6）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from src.common.activity import doing
from src.motion.controller import MotionController
from src.motion.base import MotionAborted
from src.motion.step_teleport import with_step_edges
from src.topology.planner import find_path


@dataclass
class NavResult:
    ok: bool
    reason: str
    final_platform: int | None
    steps: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class Navigator:
    # 同一条边第 n 次失败加的惩罚（秒），之后每次加最后一档。10-31：P19→P18（1.3s）失败一次就加 30s，
    # 比绕 P20→P22→…→P11 下跳到 P18（约 20s）还贵，于是从 P19 往下走去绕路。
    PENALTY_STEPS = (5.0, 15.0, 30.0)
    PENALTY_TTL_S = 120.0     # 最后一次失败后这么久没再失败就清掉（不清的话整个会话都绕开这条边）

    def __init__(self, motion: MotionController, failure_penalty: float | None = None,
                 max_failures: int = 4, max_steps: int = 30):
        self.motion = motion
        self.penalty: dict[int, float] = {}
        self._failed: dict[int, tuple[int, float]] = {}     # 边 → (失败次数, 最后一次失败时刻)
        self.penalty_steps = self.PENALTY_STEPS if failure_penalty is None else (float(failure_penalty),)
        self.max_failures = max_failures
        self.max_steps = max_steps
        # 路上的怪与动作实测额外耗时（src/motion/route_risk.py）；None = 只按拓扑的理想耗时规划。
        # 只在 avoid_mobs 时生效：定点巡逻会话打开（掉台回定点要避开有怪的窄平台），其他巡逻模式要去有怪的地方
        self.risk = None
        self.avoid_mobs = False
        self._step_graph = None         # (拓扑对象, 参数, 加了瞬移上台阶边的副本)

    def planning_graph(self):
        """规划用的拓扑：能瞬移时多加「瞬移上一级台阶」的边（运行时生成，不改拓扑文件）。"""
        m = self.motion
        params = getattr(m, 'step_teleport_params', lambda: None)()
        if params is None:
            return m.graph
        cached = self._step_graph
        if cached is None or cached[0] is not m.graph or cached[1] != params:
            cached = self._step_graph = (m.graph, params, with_step_edges(m.graph, params))
        return cached[2]

    def _step_penalty(self, cur: int, x: float):
        """瞬移上台阶要先朝跌落边走一段才能进起点区间时，本轮不考虑这条边（只看当前平台，下游平台到了再判）。"""
        unsafe = getattr(self.motion, 'step_teleport_unsafe', None)

        def penalty(e) -> float:
            return 1e6 if (e.action == 'teleport' and e.source == cur and unsafe is not None
                           and unsafe(e, x)) else 0.0
        return penalty

    def route_risk(self):
        """本次规划要加的额外代价（edge → 秒）；不避怪时为 None。"""
        return self.risk.snapshot() if self.avoid_mobs and self.risk is not None else None

    def _penalize(self, edge_id: int) -> None:
        count = self._failed.get(edge_id, (0, 0.))[0] + 1
        self._failed[edge_id] = (count, self.motion.clock())
        steps = self.penalty_steps
        self.penalty[edge_id] = self.penalty.get(edge_id, 0.0) + steps[min(count, len(steps)) - 1]

    def _expire_penalties(self) -> None:
        now = self.motion.clock()
        for edge_id, (_, last) in list(self._failed.items()):
            if now - last >= self.PENALTY_TTL_S:
                del self._failed[edge_id]
                self.penalty.pop(edge_id, None)

    def _current_platform(self) -> int | None:
        with doing(getattr(self.motion, 'activity', None), 'find_platform'):
            return self._find_platform()

    def _find_platform(self) -> int | None:
        m = self.motion
        pose = m._pose()
        if pose.platform_id is not None:
            return pose.platform_id
        if pose.rope_id is not None:        # 挂在绳上：普通梯向上爬出；悬空锁链（uf=0）爬顶侧跳出绳
            rope = next((r for r in m.graph.ropes if r.id == pose.rope_id), None)
            jump_edge = (next((e for e in m.graph.edges if e.action == "climb_jump" and e.rope_id == rope.id), None)
                         if rope is not None and not rope.upper_exit else None)
            if jump_edge is not None and hasattr(m, "_finish_climb_jump"):
                landed, _ = m._finish_climb_jump(jump_edge, rope)
                return landed
            m._key_down("up")
            try:
                return m.wait_landing(timeout=m.p.climb_timeout)
            finally:
                m.driver.key_up("up")
        return m.wait_landing()

    def navigate(self, goal: int, goal_x: float | None = None, aim_x: float | None = None) -> NavResult:
        """``goal_x``：到平台后再走到这个 x。``aim_x``：只到平台、不走过去，但最后一跳是下跳时
        直接在这个 x 上方跳（脱困导航只到平台，定点 x 由随后单独的 walk 完成）。"""
        with doing(getattr(self.motion, 'activity', None), 'navigate'):
            return self._navigate(goal, goal_x, aim_x)

    def _navigate(self, goal: int, goal_x: float | None = None, aim_x: float | None = None) -> NavResult:
        m = self.motion
        steps, failures = [], 0
        m.reset_narrow_retries()
        self._expire_penalties()
        m.goal_platform, m.goal_x = goal, goal_x if goal_x is not None else aim_x
        try:
            for _ in range(self.max_steps):
                cur = self._current_platform()
                if cur is None:
                    return NavResult(False, "无法确定当前平台", None, steps)
                if cur == goal:
                    if goal_x is not None:
                        p = m.graph.platforms[goal]
                        m.walk_to_x(goal_x, bounds=(p.x_min, p.x_max))
                    return NavResult(True, "", cur, steps)
                x = m._pose().x
                risk = self.route_risk() or (lambda e: 0.0)
                step = self._step_penalty(cur, x)
                plan = find_path(self.planning_graph(), cur, x, goal, m.walk_speed,
                                 penalty=lambda e: self.penalty.get(e.id, 0.0) + risk(e) + step(e))
                if plan is not None and any(s.edge.action == 'teleport' and step(s.edge) for s in plan.steps):
                    # 只剩朝跌落边走去瞬移这一条路：退回原拓扑规划（不冒连锁掉落的险）
                    plan = find_path(m.graph, cur, x, goal, m.walk_speed,
                                     penalty=lambda e: self.penalty.get(e.id, 0.0) + risk(e))
                if plan is None or not plan.steps:
                    return NavResult(False, f"P{cur} 到 P{goal} 无路径", cur, steps)
                edge = plan.steps[0].edge
                res = m.execute(edge)
                steps.append({"edge": edge.id, "action": edge.action, "dir": edge.direction,
                              "from": edge.source, "to": edge.target, "ok": res.ok,
                              "landed": res.landed, "reason": res.reason,
                              "elapsed": res.elapsed, "samples": res.samples})
                if res.reason == "急停":
                    return NavResult(False, "急停", res.landed, steps)
                if not res.ok:
                    remaining = m.narrow_retries_remaining(edge)
                    if remaining == 0:
                        return NavResult(False, "斜跳抓绳重试已耗尽", res.landed, steps)
                    # 极窄平台可能掉到下层：先按原规划恢复，保留档位和次数。
                    # 只为明确的抓绳落地失败保留重试；恢复失败仍受原4次/30步上限约束。
                    if (remaining is not None and remaining > 0
                            and res.reason == "抓绳失败并落到其他平台"):
                        self._penalize(edge.id)
                        continue
                    failures += 1
                    # 上去了又被怪打回：这条边本身没问题，不加惩罚，原地再来（仍计入失败上限）
                    if not getattr(res, "knocked_back", False):
                        self._penalize(edge.id)
                    if failures >= self.max_failures:
                        return NavResult(False, f"连续失败 {failures} 次", res.landed, steps)
            return NavResult(False, "超过最大步数", None, steps)
        except MotionAborted as exc:
            return NavResult(False, str(exc), None, steps)
        finally:
            getattr(m.driver, "release_soft", m.driver.release_all)()
            m.reset_narrow_retries()
            m.goal_platform = m.goal_x = None
