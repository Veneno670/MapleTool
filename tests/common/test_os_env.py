"""进程级高精度定时与防后台电源节流守卫测试。"""
from __future__ import annotations

import sys
import time

from src.common import os_env
from src.common.os_env import (
    ProcessPerformanceGuard,
    _THROTTLE_EXECUTION_SPEED,
    _THROTTLE_IGNORE_TIMER_RESOLUTION,
)


def test_guard_acquire_and_release_are_idempotent_and_paired():
    calls = []

    def timer_fn(enable: bool, period_ms: int = 1) -> bool:
        calls.append(("timer", enable, period_ms))
        return True

    def throttle_fn() -> int:
        calls.append(("throttle_on",))
        return _THROTTLE_EXECUTION_SPEED | _THROTTLE_IGNORE_TIMER_RESOLUTION

    def restore_fn() -> bool:
        calls.append(("throttle_off",))
        return True

    g = ProcessPerformanceGuard(timer_fn=timer_fn, throttle_fn=throttle_fn, restore_throttle_fn=restore_fn)
    st1 = g.acquire()
    st2 = g.acquire()  # 重复调用幂等，不重复请求
    assert st1 == st2 == {
        "active": True,
        "timer_1ms": True,
        "power_throttling_disabled": True,
        "timer_resolution_protected": True,
    }
    assert calls == [("timer", True, 1), ("throttle_on",)]

    g.release()
    g.release()  # 重复释放幂等，不重复归还
    assert g.status() == {
        "active": False,
        "timer_1ms": False,
        "power_throttling_disabled": False,
        "timer_resolution_protected": False,
    }
    assert calls == [("timer", True, 1), ("throttle_on",), ("timer", False, 1), ("throttle_off",)]


def test_guard_handles_api_failure_silently_without_unmatched_release():
    calls = []

    def timer_fail(enable: bool, period_ms: int = 1) -> bool:
        calls.append(("timer", enable))
        return False

    def throttle_fail() -> int:
        calls.append(("throttle_on",))
        return 0

    def restore_fn() -> bool:
        calls.append(("throttle_off",))
        return True

    g = ProcessPerformanceGuard(timer_fn=timer_fail, throttle_fn=throttle_fail, restore_throttle_fn=restore_fn)
    st = g.acquire()
    assert st["active"] is True
    assert st["timer_1ms"] is False
    assert st["power_throttling_disabled"] is False
    assert st["timer_resolution_protected"] is False
    g.release()
    # 之前没成功申请到的资源，绝不误调释放
    assert calls == [("timer", True), ("throttle_on",)]


def test_global_refcount_and_atexit_cleanup_work_on_windows():
    if sys.platform != "win32":
        return
    # 确保测试前干净
    os_env._cleanup_on_exit()
    g1 = ProcessPerformanceGuard()
    g2 = ProcessPerformanceGuard()
    try:
        s1 = g1.acquire()
        s2 = g2.acquire()
        assert s1["timer_1ms"] is True
        assert s1["power_throttling_disabled"] is True
        assert s1["timer_resolution_protected"] is True
        assert s2 == s1
        assert os_env._timer_refs == 2 and os_env._throttle_refs == 2

        # 实测 1ms 定时精度下 sleep(0.033) 不会退化成 46.8ms（21.7 FPS）
        samples = []
        for _ in range(5):
            t0 = time.perf_counter()
            time.sleep(0.033)
            samples.append(time.perf_counter() - t0)
        assert sorted(samples)[2] < 0.040

        g1.release()
        assert os_env._timer_refs == 1 and os_env._throttle_refs == 1
        g2.release()
        assert os_env._timer_refs == 0 and os_env._throttle_refs == 0
    finally:
        g1.release()
        g2.release()
        os_env._cleanup_on_exit()

    # 验证未显式 release 时，atexit 清理钩子能安全归还全部引用
    g3 = ProcessPerformanceGuard()
    g3.acquire()
    assert os_env._timer_refs == 1 and os_env._throttle_refs == 1
    os_env._cleanup_on_exit()
    assert os_env._timer_refs == 0 and os_env._throttle_refs == 0
