"""M6 测谎小游戏自动通关：小游戏进行中经 ESP32 相对鼠标把光标平滑移到跟踪目标中心，F7 全局中断本轮。"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .clean_follow import CleanFollowFilter
from .human_mouse import HumanPursuitFilter

log = logging.getLogger(__name__)

TRACE_KEEP = 30
TRACE_MAX_ROWS = 10000


class MouseFollower:
    def __init__(self, hwnd: Callable[[], int] | None = None, allowed: Callable[[], bool] = lambda: False,
                 interrupt_key: str = "F7", backend=None, trace_dir: Path | None = None,
                 smoother: CleanFollowFilter | HumanPursuitFilter | None = None):
        if backend is None:
            raise ValueError("MouseFollower 需要提供双机硬件鼠标后端 backend")
        self.hwnd, self.allowed = hwnd, allowed
        self.interrupt_key = interrupt_key
        self.backend = backend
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
        # 开局等反应的那一下光标不动（准星已出现）：仅在倒计时未核对过时兜底核对一次（双机相对鼠标）
        self.verify: Callable[[], object] | None = None
        self._verify_at: float | None = None

    def _set_streaming(self, active: bool) -> None:
        dev = getattr(self.backend, "device", None)
        if dev is not None and hasattr(dev, "streaming_mouse"):
            dev.streaming_mouse = bool(active)

    def _to_screen(self, x: float, y: float) -> tuple[int, int] | None:
        ix, iy = int(round(x)), int(round(y))
        if callable(self.hwnd):
            return self.backend.client_to_screen(self.hwnd(), ix, iy)
        return self.backend.client_to_screen(ix, iy)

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
                if hasattr(self.smoother, "begin_round"):
                    self.smoother.begin_round(now)  # 清统计、重新启用倒计时静止保持（从此刻起算时间上限）
        self._set_streaming(True)
        log.warning("[M6] 测谎小游戏开始，%s鼠标自动跟随（%s 中断本轮）",
                    f"{delay * 1000:.0f}ms 后" if delay > 0 else "", self.interrupt_key)

    def end(self) -> None:
        self._set_streaming(False)
        with self._lock:
            if self.active:
                stats = self.smoother.summary() if hasattr(self.smoother, "summary") else None
                log.warning("[M6] 测谎小游戏结束，鼠标跟随 %d 次%s%s", self.moves,
                            "（已被中断）" if self.interrupted else "",
                            f"；坐标清洗：认定跳变 {stats['jumps']} 次、丢弃尖峰点 {stats['dropped']} 个、"
                            f"拿不准先不认 {stats.get('held', 0)} 帧" if stats else "")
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
        self._set_streaming(False)
        with self._lock:
            if self.active and not self.interrupted:
                self.interrupted = True
                log.warning("[M6] 鼠标跟随中断：%s", reason)

    def follow(self, x: float, y: float, uncertainty=None) -> bool:
        """x, y 为客户区像素（MapleTool 捕获帧即客户区）；uncertainty 为跟踪器的 (候选分歧 px, 置信度)，
        交给 clean_follow 做「拿不准先不跟」，并写进跟随记录（spread/conf）。"""
        if not self.active or self.interrupted:
            return False
        if self.backend.key_down(self.interrupt_key):
            self.interrupt(f"用户按下 {self.interrupt_key}")
            return False
        if not self.allowed():
            if self.smoother is not None:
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
            if self.smoother is not None:
                # 滤波按屏幕坐标计算，并以实际光标为起点（clean_follow、human_pursuit）
                base = self._to_screen(x, y)
                if base is None:
                    self.smoother.reset()
                    return False
                if isinstance(self.smoother, CleanFollowFilter):
                    sx, sy = self.smoother.step(base, time.perf_counter(), cursor, uncertainty)
                else:
                    sx, sy = self.smoother.step(base, time.perf_counter(), cursor)
                pt = (int(round(sx)), int(round(sy)))
                # 日志中的 target/smoothed 仍用客户区坐标；发送点始终为屏幕坐标。
                x, y = x + sx - base[0], y + sy - base[1]
            else:
                pt = self._to_screen(x, y)
            if pt is None:
                return False
            moved = pt != self.last_screen
            if self.smoother is not None and cursor is not None:
                moved = pt != tuple(cursor)
            started = time.perf_counter()
            with self._lock:
                # 计算期间可能已急停、退出小游戏或失焦，发送前再次检查。
                if not self.active or self.interrupted or not self.allowed():
                    return False
                if self.backend.key_down(self.interrupt_key):
                    self._set_streaming(False)
                    self.interrupted = True
                    return False
                if moved:
                    self.backend.move(*pt)
                sent = time.perf_counter()
                self.last_screen = pt
                if moved:
                    self.moves += 1
                if self.trace_dir and len(self._trace) < TRACE_MAX_ROWS:
                    row = {"t": round(started, 4), "send_ms": round((sent - started) * 1000, 2),
                           "target": [round(raw[0], 1), round(raw[1], 1)],
                           "smoothed": [round(x, 1), round(y, 1)], "screen": pt,
                           "cursor": cursor, "moved": moved}
                    if uncertainty is not None:
                        spread, conf = uncertainty
                        row["spread"] = None if spread is None else round(float(spread), 1)
                        row["conf"] = None if conf is None else round(float(conf), 3)
                    self._trace.append(row)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.exception("鼠标跟随失败")
            return False

    def status(self) -> dict:
        with self._lock:
            return {"active": self.active, "interrupted": self.interrupted, "moves": self.moves,
                    "last_screen": self.last_screen, "interrupt_key": self.interrupt_key,
                    "error": self.last_error}
