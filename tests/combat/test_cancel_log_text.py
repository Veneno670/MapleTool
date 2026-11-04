"""Combat logs a real emergency stop apart from routine action interruptions."""
import threading
from types import SimpleNamespace

from src.combat.control.actions import ActionMixin
from src.motion.controller import MotionAborted


def loop(reason='', external=False):
    cancel = threading.Event()
    if external:
        cancel.set()
    return SimpleNamespace(core=SimpleNamespace(executor=SimpleNamespace(cancel=cancel)),
                           _cancel_reason=reason, _CANCEL_LABELS=ActionMixin._CANCEL_LABELS)


def text(state, exc):
    return ActionMixin._cancel_log_text(state, exc)


def test_routine_interruptions_are_not_called_emergency_stop():
    assert text(loop('chase_engage'), MotionAborted('急停')) == '战斗动作中断: 追到怪物，停步出手'
    assert text(loop('single_switch'), MotionAborted('急停')) == '战斗动作中断: 单平台改换目标'
    assert text(loop('anchor_sweep'), MotionAborted('急停')) == '战斗动作中断: anchor_sweep'


def test_external_stop_still_reads_emergency_stop():
    assert text(loop('chase_engage', external=True), MotionAborted('急停')) == '战斗动作取消: 急停'
    assert text(loop(external=True), MotionAborted('定位丢失')) == '战斗动作取消: 急停（定位丢失）'


def test_other_aborts_keep_their_own_message():
    assert text(loop(), MotionAborted('走不出平台（可能有墙）')) == '战斗动作取消: 走不出平台（可能有墙）'
