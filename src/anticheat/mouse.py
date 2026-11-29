"""M6 测谎小游戏自动通关：小游戏进行中把鼠标移到 identity-v6d 跟踪的图形中心。

移植自 liedetect_0930/tools/input_controller.py 的 MouseFollower：
SetCursorPos + 绝对坐标 mouse_event（用户实测游戏能识别），F7 全局中断本轮。
与键盘输入一致：只在「允许控制」打开且游戏在前台时移动。
鼠标左键只用于点击测谎通过弹窗的「确认」（click）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from src.input.mouse import Win32Mouse

from .smoothing import OneEuroFilter2D, PursuitFilter
from .human_mouse import HumanPursuitFilter

log = logging.getLogger(__name__)

TRACE_KEEP = 30
TRACE_MAX_ROWS = 10000


class MouseFollower:
    def __init__(self, hwnd: Callable[[], int], allowed: Callable[[], bool],
                 interrupt_key: str = "F7", backend=None, trace_dir: Path | None = None,
                 smoother: OneEuroFilter2D | PursuitFilter | HumanPursuitFilter | None = None):
        self.hwnd, self.allowed = hwnd, allowed
        self.interrupt_key = interrupt_key
        self.backend = backend or Win32Mouse()
        self._lock = threading.Lock()
        self.active = self.interrupted = False
        self.moves = 0
        self.last_screen: tuple[int, int] | None = None
        self.last_error = ""
        self.trace_dir = trace_dir
        self._trace: list[dict] = []
        self.smoother = smoother  # None：直接跟随跟踪器原始点
        # 小游戏出现后等多久才开始跟随（秒；人看到图形再动手，11-25）；None=立即
        self.reaction: Callable[[], float] | None = None
        self._start_after: float | None = None
        # 开局等反应的那一下光标不动（准星已出现）：核对一次光标位置（双机相对鼠标，11-26）；None=不核对
        self.verify: Callable[[], object] | None = None
        self._verify_at: float | None = None

    def begin(self) -> None:
        delay = max(0.0, float(self.reaction())) if self.reaction is not None else 0.0
        with self._lock:
            self.active, self.interrupted, self.moves, self.last_screen = True, False, 0, None
            self._trace = []
            now = time.perf_counter()
            self._start_after = now + delay if delay > 0 else None
            self._verify_at = now + min(0.1, delay / 2) if self.verify is not None and delay > 0 else None
            if self.smoother is not None:
                self.smoother.reset()
        log.warning("[M6] 测谎小游戏开始，%s鼠标自动跟随（%s 中断本轮）",
                    f"{delay * 1000:.0f}ms 后" if delay > 0 else "", self.interrupt_key)

    def end(self) -> None:
        with self._lock:
            if self.active:
                log.warning("[M6] 测谎小游戏结束，鼠标跟随 %d 次%s", self.moves,
                            "（已被中断）" if self.interrupted else "")
            self.active = False
            if self.smoother is not None:
                self.smoother.reset()
            trace, self._trace = self._trace, []
        flush = getattr(self.backend, "flush", None)
        if flush is not None:
            flush()
        self._save_trace(trace)

    def _save_trace(self, trace: list[dict]) -> None:
        """每行一次跟随；target 是跟踪器原始点，smoothed 是平滑后实际要去的点；cursor 是发送本次移动前读到的光标，即上一次移动的实际落点。"""
        if not self.trace_dir or not trace:
            return
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jsonl"
            with open(self.trace_dir / name, "w", encoding="utf-8") as file:
                file.write(json.dumps({"backend": type(self.backend).__name__}) + "\n")
                file.writelines(json.dumps(row) + "\n" for row in trace)
            for old in sorted(self.trace_dir.glob("*.jsonl"))[:-TRACE_KEEP]:
                old.unlink()
        except OSError:
            log.exception("保存鼠标跟随诊断失败")

    def interrupt(self, reason: str) -> None:
        with self._lock:
            if self.active and not self.interrupted:
                self.interrupted = True
                log.warning("[M6] 鼠标跟随中断：%s", reason)

    def follow(self, x: float, y: float) -> bool:
        """x, y 为客户区像素（MapleTool 捕获帧即客户区）。"""
        if not self.active or self.interrupted:
            return False
        if self.backend.key_down(self.interrupt_key):
            self.interrupt(f"用户按下 {self.interrupt_key}")
            return False
        if not self.allowed():
            if isinstance(self.smoother, HumanPursuitFilter):
                self.smoother.reset()
            return False
        start_after = self._start_after
        if start_after is not None:
            now = time.perf_counter()
            if self._verify_at is not None and now >= self._verify_at:
                self._verify_at = None
                try:
                    self.verify()
                except Exception:
                    log.exception("测谎开局核对光标失败")
            if now < start_after:
                return False          # 反应时间内不动；平滑器不步进，之后从光标处滑入
            self._start_after = None
        try:
            raw = (x, y)
            cursor = self.backend.cursor() if hasattr(self.backend, "cursor") else None
            if isinstance(self.smoother, HumanPursuitFilter):
                base = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
                if base is None:
                    self.smoother.reset()
                    return False
                sx, sy = self.smoother.step(base, time.perf_counter(), cursor)
                pt = (int(round(sx)), int(round(sy)))
                # 日志中的 target/smoothed 仍用客户区坐标；发送点始终为屏幕坐标。
                x, y = x + sx - base[0], y + sy - base[1]
            elif isinstance(self.smoother, PursuitFilter):
                origin = None
                if self.last_screen is None and cursor is not None and self.smoother.entry_s > 0:
                    # 光标的客户区坐标 = 目标客户区坐标 + (光标屏幕坐标 - 目标屏幕坐标)
                    base = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
                    if base is not None:
                        origin = (x + cursor[0] - base[0], y + cursor[1] - base[1])
                x, y = self.smoother(x, y, time.perf_counter(), origin)
            elif self.smoother is not None:
                x, y = self.smoother(x, y, time.perf_counter())
            if not isinstance(self.smoother, HumanPursuitFilter):
                pt = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
            if pt is None:
                return False
            moved = pt != self.last_screen
            if isinstance(self.smoother, HumanPursuitFilter) and cursor is not None:
                moved = pt != tuple(cursor)
            started = time.perf_counter()
            with self._lock:
                # 计算期间可能已急停、退出小游戏或失焦，发送前再次检查。
                if not self.active or self.interrupted or not self.allowed():
                    return False
                if self.backend.key_down(self.interrupt_key):
                    self.interrupted = True
                    return False
                if moved:
                    self.backend.move(*pt)
                sent = time.perf_counter()
                self.last_screen = pt
                if moved:
                    self.moves += 1
                if self.trace_dir and len(self._trace) < TRACE_MAX_ROWS:
                    self._trace.append({"t": round(started, 4), "send_ms": round((sent - started) * 1000, 2),
                                        "target": [round(raw[0], 1), round(raw[1], 1)],
                                        "smoothed": [round(x, 1), round(y, 1)], "screen": pt,
                                        "cursor": cursor, "moved": moved})
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.exception("鼠标跟随失败")
            return False

    def click(self, x: float, y: float) -> bool:
        """在客户区 (x, y) 点击一次鼠标左键；需允许控制且游戏在前台。"""
        if not self.allowed():
            return False
        try:
            pt = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
            if pt is None:
                return False
            self.backend.click(*pt)
            with self._lock:
                self.last_screen = pt
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.exception("鼠标点击失败")
            return False

    def status(self) -> dict:
        with self._lock:
            return {"active": self.active, "interrupted": self.interrupted, "moves": self.moves,
                    "last_screen": self.last_screen, "interrupt_key": self.interrupt_key,
                    "error": self.last_error}
