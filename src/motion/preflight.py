"""动作线程局部的落地检查；普通导航无回调，恢复作用域结束后自动撤销。"""
from contextlib import contextmanager
from contextvars import ContextVar

_ground_check = ContextVar('motion_ground_check', default=None)


@contextmanager
def ground_preflight(check):
    token = _ground_check.set(check)
    try:
        yield
    finally:
        _ground_check.reset(token)


def before_ground_move(platform):
    check = _ground_check.get()
    return bool(check is not None and check(platform))
