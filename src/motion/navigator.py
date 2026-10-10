"""平台导航：观察 → 规划 → 执行一条边 → 验证 → 失败则给该边加惩罚并重新规划（设计 05 §2.2/§6）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from src.motion.controller import MotionAborted, MotionController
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
    def __init__(self, motion: MotionController, failure_penalty: float = 30.0,
                 max_failures: int = 4, max_steps: int = 30):
        self.motion = motion
        self.penalty: dict[int, float] = {}
        self.failure_penalty = failure_penalty
        self.max_failures = max_failures
        self.max_steps = max_steps

    def _current_platform(self) -> int | None:
        m = self.motion
        pose = m._pose()
        if pose.platform_id is not None:
            return pose.platform_id
        if pose.rope_id is not None:        # 挂在绳上：先向上爬出
            m.driver.key_down("up")
            try:
                return m.wait_landing(timeout=m.p.climb_timeout)
            finally:
                m.driver.key_up("up")
        return m.wait_landing()

    def navigate(self, goal: int, goal_x: float | None = None) -> NavResult:
        m = self.motion
        steps, failures = [], 0
        m.reset_narrow_retries()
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
                plan = find_path(m.graph, cur, x, goal, m.walk_speed,
                                 penalty=lambda e: self.penalty.get(e.id, 0.0))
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
                        return NavResult(False, "极窄平台抓绳重试已耗尽", res.landed, steps)
                    # 极窄平台可能掉到下层：先按原规划恢复，保留档位和次数。
                    # 只为明确的抓绳落地失败保留重试；恢复失败仍受原4次/30步上限约束。
                    if remaining is not None and remaining > 0 and res.reason in (
                            "抓绳失败并落到其他平台", "垂直抓绳失败并落到其他平台"):
                        self.penalty[edge.id] = self.penalty.get(edge.id, 0.0) + self.failure_penalty
                        continue
                    failures += 1
                    self.penalty[edge.id] = self.penalty.get(edge.id, 0.0) + self.failure_penalty
                    if failures >= self.max_failures:
                        return NavResult(False, f"连续失败 {failures} 次", res.landed, steps)
            return NavResult(False, "超过最大步数", None, steps)
        except MotionAborted as exc:
            return NavResult(False, str(exc), None, steps)
        finally:
            m.driver.release_all()
            m.reset_narrow_retries()
