"""双机：在采集到的 PC2 整屏画面里核对光标（11-26），记的位置偏了就改用看到的。

找光标本身见 src/capture/cursor.py；这里管什么时候核对、偏多少才纠正、两帧确认和连续找不到的计数。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

Point = tuple[float, float]


class CursorCheck:
    """双机：在采集到的 PC2 整屏画面里核对光标（画面坐标就是 PC2 屏幕坐标），记的位置偏了就改用看到的。

    相对坐标鼠标（固件 3）只靠记账知道光标在哪，有人动过 PC2 鼠标或 Windows 换算不是 1:1 时会一直偏下去；
    平时每次挪完鼠标、测谎预告挪鼠标前、测谎开局等反应的那一下、F9/失焦/画面断开恢复后各核对一次。

    11-27 实测：F9 暂停时用户手动挪过 PC2 鼠标，记账偏了 930px，只在记的位置附近 48px 找就再也找不回来。
    现在附近找不到就整屏找（真光标的匹配误差 7~26、画面里别处最像的也在 70 以上，27 帧离线统计）；
    要纠正时再取一帧，光标在两帧里位置一致（≤2px）才采用——画面经 PC2、采集卡过来有延迟，单帧可能
    拍到移动途中的光标（01:18 那次「偏 37.8px」多半就是）。整屏也找不到时由 IdleMouse 归位。"""

    def __init__(self, backend, frame_source: Callable[[], tuple | None], finder=None,
                 tolerance_px: float = 2.0, clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep, settle_s: float = 0.08,
                 confirm_px: float = 2.0, lost_after: int = 2):
        if finder is None:
            from src.capture.cursor import CursorFinder
            finder = CursorFinder()
        self.backend, self.frame_source, self.finder = backend, frame_source, finder
        self.tolerance = float(tolerance_px)
        self.clock, self.sleep = clock, sleep
        self.settle_s, self.confirm_px = float(settle_s), float(confirm_px)
        self.lost_after = int(lost_after)
        self.checks = self.found = self.corrected = self.unstable = 0
        self.max_drift = 0.0
        self.misses = 0          # 连续几次整屏都没找到
        self.suspect = False     # 暂停/失焦/断开过：光标可能被人挪过，下次挪动前先核对
        self._lock = threading.Lock()
        self._async_busy = False

    @property
    def lost(self) -> bool:
        return self.misses >= self.lost_after

    def _packet(self, after: float | None, timeout: float):
        deadline = self.clock() + timeout
        while True:
            packet = self.frame_source()
            if packet is not None and (after is None or packet[1] >= after):
                return packet
            if self.clock() >= deadline:
                return None
            self.sleep(0.02)

    def _frame(self, after: float | None, timeout: float):
        packet = self._packet(after, timeout)
        return None if packet is None else packet[0]

    def _find(self, frame, expected):
        """先在记的位置附近找，没有再整屏找。返回 (hit, "near"|"full"|None)。"""
        if expected is not None:
            hit = self.finder.find(frame, expected)
            if hit is not None:
                return hit, "near"
        hit = self.finder.find(frame)
        return hit, ("full" if hit is not None else None)

    def _settled(self, hit, ts: float, rounds: int = 3):
        """再取后面的帧：相邻两帧光标位置一致（≤confirm_px）才算停稳，返回停稳的位置，否则 None。"""
        for _ in range(rounds):
            packet = self._packet(ts + self.settle_s, 0.5)
            if packet is None:
                return None
            again = self.finder.find(packet[0], (hit.x, hit.y))
            if again is None:
                again = self.finder.find(packet[0])
            if again is None:
                return None
            if math.hypot(again.x - hit.x, again.y - hit.y) <= self.confirm_px:
                return again
            hit, ts = again, packet[1]
        return None

    def locate(self, near: Point | None = None) -> tuple[int, int] | None:
        """在最新一帧里找光标（near=None 时整屏找，约 75ms）。"""
        frame = self._frame(None, 0.0)
        hit = None if frame is None else self.finder.find(frame, near)
        return None if hit is None else (hit.x, hit.y)

    def check(self, why: str, after: float | None = None, timeout: float = 0.0,
              min_fix_px: float | None = None) -> dict | None:
        """after：只用这个时刻之后采到的帧（刚挪完鼠标时要等画面跟上）。返回核对记录，没有画面时 None。
        min_fix_px：偏差超过它才纠正（默认 tolerance）。测谎开局看的是绿色准星，它和真实光标的相对位置
        各局不一样（11-26 三局录像：两局准星在光标左上约 30px、一局重合），只在明显丢了位置时才纠正。"""
        with self._lock:
            packet = self._packet(after, timeout)
            if packet is None:
                return None
            frame, ts = packet[0], packet[1]
            expected = self.backend.cursor() if hasattr(self.backend, "cursor") else None
            hit, where = self._find(frame, expected)
            self.checks += 1
            rec = {"why": why, "expected": None if expected is None else [int(v) for v in expected],
                   "seen": None, "kind": None, "rms": None, "drift": None, "corrected": False,
                   "where": where, "stable": None}
            if hit is None:
                self.misses += 1
            else:
                self.found += 1
                self.misses = 0
                rec.update(seen=[hit.x, hit.y], kind=hit.kind, rms=hit.rms)
                drift = None if expected is None else math.hypot(hit.x - expected[0], hit.y - expected[1])
                rec["drift"] = None if drift is None else round(drift, 1)
                if drift is not None:
                    self.max_drift = max(self.max_drift, drift)
                resync = getattr(self.backend, "resync", None)
                limit = self.tolerance if min_fix_px is None else float(min_fix_px)
                if resync is not None and (drift is None or drift > limit):
                    settled = self._settled(hit, ts)
                    rec["stable"] = settled is not None
                    if settled is not None:
                        resync((settled.x, settled.y))
                        rec["seen"] = [settled.x, settled.y]
                        self.corrected += 1
                        rec["corrected"] = True
                        self.suspect = False
                    else:
                        # 两帧对不上（光标正被挪动）：这次不改，但记的位置多半已经不对了，
                        # 标为可疑，下一次挪鼠标前先核对（11-28：23:45 偏 247px 没纠正，靠 F9 后才改对）
                        self.unstable += 1
                        self.suspect = True
                else:
                    self.suspect = False
            rec["misses"] = self.misses
            log.info("光标核对 %s", json.dumps(rec, ensure_ascii=False))
            return rec

    def check_async(self, why: str, min_fix_px: float | None = None) -> None:
        """测谎开局用：整屏找 + 再取一帧要 0.1~0.2 秒，放到单独线程，不拖慢测谎线程。"""
        if self._async_busy:
            return
        self._async_busy = True

        def run():
            try:
                self.check(why, min_fix_px=min_fix_px)
            except Exception:
                log.exception("核对光标失败（%s）", why)
            finally:
                self._async_busy = False
        threading.Thread(target=run, name="CursorCheck", daemon=True).start()
