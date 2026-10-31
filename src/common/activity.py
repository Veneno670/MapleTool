"""动作线程「正在做什么」的轻量标注：只给诊断用（回位时间构成），不参与任何决策。

动作线程用 ``with activity.doing('wait_still'):`` 压栈，``swap()`` 在同一层里换成下一个步骤；
决策线程每拍读 ``current()``（最内两层，如 ``takeoff_align/wait_still``）归类这一拍的耗时。
读写都不加锁：栈只由动作线程改，读到的是某一瞬间的栈，诊断精度足够。
"""
from contextlib import contextmanager, nullcontext


class Activity:
    def __init__(self):
        self._stack = []

    @contextmanager
    def doing(self, label):
        depth = len(self._stack)
        self._stack.append(label)
        try:
            yield
        finally:
            del self._stack[depth:]

    def swap(self, label):
        """同一层换成下一个步骤（不必为每段改缩进）。"""
        if self._stack:
            self._stack[-1] = label

    def current(self):
        stack = tuple(self._stack)
        return '/'.join(stack[-2:]) if stack else None

    def clear(self):
        self._stack.clear()


def doing(activity, label):
    """``activity`` 可以为 None（测试替身、没有运动控制器）：此时什么都不做。"""
    return activity.doing(label) if activity is not None else nullcontext()


def swap(activity, label):
    if activity is not None:
        activity.swap(label)
