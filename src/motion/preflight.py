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


def before_ground_move(platform, edge=None):
    """``edge``：接下来要走的动作边；清怪方据此只打路线前方的怪（11-08 用户：身后的怪不打，路线优先）。"""
    check = _ground_check.get()
    if check is None:
        return False
    return bool(check(platform, edge) if getattr(check, 'wants_edge', False) else check(platform))


def landing_threat(platform, zone):
    """只判断不动手：站在 ``platform`` 上，落点区间 ``zone``（目标平台, x_lo, x_hi）里有没有技能够得着的怪。"""
    check = getattr(_ground_check.get(), 'landing_threat', None)
    return bool(check is not None and check(platform, zone))
