"""白名单动作序列：校验 + 执行。只允许逻辑键与有限时长，执行结束必释放全部按键。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from src.input.humanize import hold_s
from src.input.input_driver import InputBlocked, InputDriver


class ActionError(ValueError):
    pass


class ExecutorBusy(RuntimeError):
    pass


@dataclass(frozen=True)
class Limits:
    max_sequence_ms: int
    max_steps: int
    max_wait_ms: int

    @classmethod
    def from_cfg(cls, bcfg: dict) -> Limits:
        return cls(int(bcfg["max_sequence_ms"]), int(bcfg["max_steps"]), int(bcfg["max_wait_ms"]))


def validate(steps, allowed_keys: set[str], limits: Limits) -> tuple[list[dict], int]:
    """返回 (规范化步骤, 预计总时长 ms)。步骤格式：
    {"down": key} | {"up": key} | {"tap": key, "ms": 50} | {"wait": ms}
    """
    if not isinstance(steps, list) or not steps:
        raise ActionError("steps 必须是非空列表")
    if len(steps) > limits.max_steps:
        raise ActionError(f"步骤数超过上限 {limits.max_steps}")
    normalized, total = [], 0
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or len(set(step) - {"ms"}) != 1:
            raise ActionError(f"第 {i} 步格式错误: {step}")
        op = next(k for k in step if k != "ms")
        if op in ("down", "up", "tap"):
            key = step[op]
            if key not in allowed_keys:
                raise ActionError(f"第 {i} 步使用了未授权的键: {key}")
            if op == "tap":
                ms = int(step.get("ms", 50))
                if not 1 <= ms <= limits.max_wait_ms:
                    raise ActionError(f"第 {i} 步 tap 时长越界: {ms}")
                total += ms
                normalized.append({"tap": key, "ms": ms})
            else:
                normalized.append({op: key})
        elif op == "wait":
            ms = int(step["wait"])
            if not 0 <= ms <= limits.max_wait_ms:
                raise ActionError(f"第 {i} 步 wait 越界: {ms}")
            total += ms
            normalized.append({"wait": ms})
        else:
            raise ActionError(f"第 {i} 步未知操作: {op}")
    if total > limits.max_sequence_ms:
        raise ActionError(f"序列总时长 {total}ms 超过上限 {limits.max_sequence_ms}ms")
    return normalized, total


class SequenceExecutor:
    def __init__(self, driver: InputDriver, limits: Limits):
        self.driver = driver
        self.limits = limits
        self._busy = threading.Lock()
        self.cancel = threading.Event()

    @property
    def allowed_keys(self) -> set[str]:
        return set(self.driver.keymap)

    def _sleep(self, ms: int) -> None:
        if self.cancel.wait(ms / 1000.0):
            raise InputBlocked("序列被急停取消")

    def run(self, steps) -> dict:
        normalized, planned = validate(steps, self.allowed_keys, self.limits)
        if not self._busy.acquire(blocking=False):
            raise ExecutorBusy("已有动作序列在执行")
        self.cancel.clear()
        t0 = time.perf_counter()
        trace, error = [], None
        try:
            for step in normalized:
                op = next(iter(step))
                trace.append({"t_ms": round((time.perf_counter() - t0) * 1000, 1), **step})
                if op == "down":
                    self.driver.key_down(step["down"])
                elif op == "up":
                    self.driver.key_up(step["up"])
                elif op == "tap":
                    self.driver.key_down(step["tap"])
                    try:
                        dur_ms = int(round(hold_s(self.driver, step["tap"], step["ms"] / 1000.0) * 1000.0))
                        self._sleep(max(1, min(dur_ms, self.limits.max_wait_ms)))
                    finally:
                        self.driver.key_up(step["tap"])
                else:
                    self._sleep(step["wait"])
        except InputBlocked as exc:
            error = str(exc)
        finally:
            if error is not None or self.cancel.is_set():
                self.driver.release_all()
            else:
                getattr(self.driver, "release_soft", self.driver.release_all)()
            self._busy.release()
        return {
            "ok": error is None,
            "error": error,
            "planned_ms": planned,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "trace": trace,
        }
