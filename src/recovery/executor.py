"""脱困动作执行器：运行在 ``CombatLoop`` 的动作线程内，只调用现有 motion/driver 接口。

阶段说明：P3 实现 06B §8 的动作表（step_back、hop、descend、rope_exit、rope_side_jump、
rope_slide）。``navigate`` 与 ``walk`` 不经过本执行器，仍走战斗循环现有的
``CombatAction`` 路径。执行器不做成败判断：真相以动作结束后的新鲜观测为准。
"""

from __future__ import annotations

from typing import Callable

from src.recovery.contract import RecoveryCommand


def run(core, command: RecoveryCommand, wait: Callable[[float], None]) -> dict:
    """执行一条脱困指令，返回 ``{'ok': bool, 'reason': str, 'landed': int | None}``。

    ``wait`` 必须是可被急停/取消打断的等待（与 ``CombatLoop._motion_wait`` 相同语义）。
    """
    del core, wait
    raise NotImplementedError(f'脱困执行器尚未实现（P3）：{command.kind}')
