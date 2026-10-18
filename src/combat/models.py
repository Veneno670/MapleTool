"""可回放的动作、事件和统计结构。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class CombatAction:
    kind: str
    platform_id: int | None = None
    x: float | None = None
    track_id: int | None = None
    timeout_s: float = 15.
    edge_id: int | None = None  # 扫荡连续下降时指定下一条拓扑边；旧动作不指定
    edge_ids: tuple = ()        # 扫荡连续下台阶：同方向下降边链，edge_id为其首边
    then_x: float | None = None # 下降链落到末台后继续同向走到的x；None按原落点停下
    params: tuple = ()          # 脱困动作指令（kind='unstuck' 时为 (RecoveryCommand,)）


@dataclass(frozen=True)
class CombatEvent:
    timestamp: float
    kind: str
    state: str
    reason: str = ''
    track_id: int | None = None


@dataclass
class CombatStats:
    session_start: float = 0.
    total_casts: int = 0
    total_kills: int = 0
    total_approaches: int = 0
    failed_approaches: int = 0
    platforms_visited: int = 0
    avg_approach_time_s: float = 0.
    avg_kills_per_minute: float = 0.
