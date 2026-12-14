"""长时挂机的慢变节律/疲劳漂移与安全间隙微停顿（12-04，P1-5 [H7]）。

解决 5~10 小时连续长测中各小时段反应与节奏绝对平稳、零自然休息的问题：
1. RhythmDrift：每隔偏右随机 15~50 分钟微调一次节律倍率（随连续时长轻微上漂，长休息后回落），
   作用于 HoldSampler.scale（仅缩放中位偏移，绝不突破 [lo, hi] 反应极限或防卡键安全边界）；
   进攻首拍（attack_reaction）仅承受极轻微漂移以保出手速度。
2. MicroBreakScheduler：适配 7 秒固定刷新周期：
   - 起手尽量对齐刚清完波（离下一轮刷新 ≥ wave_min_left_s），白赚前 3~4s 零风险空场；
   - 停顿期间改「进框即醒」为分级威胁唤醒：远端 1~2 只新怪不打断，仅在吃花到期、
     人物被撞位移/离地/换台、同层活怪贴身（±wake_proximity_px）或框内堆积达到阈值时立刻唤醒。
"""
from __future__ import annotations

import math
import random

from src.input.humanize import HoldSampler


class HumanRhythm:
    def __init__(self, cfg: dict | None = None, now: float = 0.0, rng: random.Random | None = None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.rng = rng or random.Random()
        sigma = float(cfg.get("sigma", 0.5))
        drift_cfg = cfg.get("drift") or {}
        self.drift_enabled = self.enabled and bool(drift_cfg.get("enabled", True))
        self.fatigue_per_hour = float(drift_cfg.get("fatigue_per_hour", 0.025))
        self.fatigue_cap = float(drift_cfg.get("fatigue_cap", 0.14))
        self.scale_min = float(drift_cfg.get("scale_min", 0.92))
        self.scale_max = float(drift_cfg.get("scale_max", 1.28))
        self.attack_scale_cap = float(drift_cfg.get("attack_scale_cap", 1.10))

        brk_cfg = cfg.get("micro_breaks") or {}
        self.breaks_enabled = self.enabled and bool(brk_cfg.get("enabled", True))
        self.wave_min_left_s = float(brk_cfg.get("wave_min_left_s", 3.0))
        self.wave_max_left_s = float(brk_cfg.get("wave_max_left_s", 5.5))
        self.wave_max_wait_s = float(brk_cfg.get("wave_max_wait_s", 15.0))
        self.min_empty_s = float(brk_cfg.get("min_empty_s", 0.4))
        self.wake_proximity_px = float(brk_cfg.get("wake_proximity_px", 55.0))
        self.long_wake_proximity_px = float(brk_cfg.get("long_wake_proximity_px", 50.0))
        self.wake_vertical_px = float(brk_cfg.get("wake_vertical_px", 60.0))
        self.wake_knockback_px = float(brk_cfg.get("wake_knockback_px", 25.0))
        self.wake_crowd_count = int(brk_cfg.get("wake_crowd_count", 3))
        self.long_wake_crowd_count = int(brk_cfg.get("long_wake_crowd_count", 4))

        def _ms_triple(vals, default):
            v = vals if isinstance(vals, (list, tuple)) and len(vals) == 3 else default
            return tuple(float(x) * 1000.0 for x in v)

        self._sampler = HoldSampler({
            "drift_interval": _ms_triple(drift_cfg.get("interval_s"), (900, 1800, 3000)),
            "short_gap": _ms_triple(brk_cfg.get("short_interval_s"), (480, 960, 1800)),
            "short_dur": _ms_triple(brk_cfg.get("short_duration_s"), (3.0, 6.0, 12.0)),
            "long_gap": _ms_triple(brk_cfg.get("long_interval_s"), (2700, 4500, 7200)),
            "long_dur": _ms_triple(brk_cfg.get("long_duration_s"), (10.0, 16.0, 28.0)),
        }, sigma=sigma, rng=self.rng)

        self._session_started = float(now)
        self._rest_credit_s = 0.0
        self._drift_offset = 0.0
        self.scale = 1.0
        self.attack_scale = 1.0
        self._next_drift_at = now + self._sampler.seconds("drift_interval", 1800.0)
        self._next_short_at = now + self._sampler.seconds("short_gap", 960.0)
        self._next_long_at = now + self._sampler.seconds("long_gap", 4500.0)
        self._break: dict | None = None   # {'tier', 'started', 'until', 'planned_s', 'start_x', 'start_platform'}
        self._break_due_since: float | None = None
        self._safe_since: float | None = None

    def reset(self, now: float) -> None:
        self._session_started = float(now)
        self._rest_credit_s = 0.0
        self._drift_offset = 0.0
        self.scale = 1.0
        self.attack_scale = 1.0
        self._next_drift_at = now + self._sampler.seconds("drift_interval", 1800.0)
        self._next_short_at = now + self._sampler.seconds("short_gap", 960.0)
        self._next_long_at = now + self._sampler.seconds("long_gap", 4500.0)
        self._break = None
        self._break_due_since = None
        self._safe_since = None

    def note_rest(self, seconds: float) -> None:
        """中/长暂停与休息后回落一部分累计疲劳。"""
        if seconds >= 10.0:
            self._rest_credit_s += float(seconds) * 10.0

    @property
    def in_break(self) -> bool:
        return self._break is not None

    def evaluate_wake(self, pose: dict | None, in_range, *, flower_due: bool = False) -> str | None:
        """停顿期间的分级威胁唤醒判断：返回唤醒原因字符串，None 表示继续停顿。"""
        b = self._break
        if b is None:
            return None
        if flower_due:
            return "flower_due"
        if pose:
            if pose.get("grounded") is False or pose.get("rope") is not None:
                return "ungrounded"
            start_pid = b.get("start_platform")
            pid = pose.get("platform")
            if start_pid is not None and pid is not None and pid != start_pid:
                return "platform_changed"
            start_x = b.get("start_x")
            x = pose.get("x")
            if (start_x is not None and x is not None and math.isfinite(float(x))
                    and abs(float(x) - start_x) >= self.wake_knockback_px):
                return "knockback"
        mobs = in_range or ()
        tier = b.get("tier")
        crowd_limit = self.long_wake_crowd_count if tier == "long" else self.wake_crowd_count
        if crowd_limit > 0 and len(mobs) >= crowd_limit:
            return "crowd"
        prox_px = self.long_wake_proximity_px if tier == "long" else self.wake_proximity_px
        if prox_px > 0 and pose and pose.get("x") is not None and pose.get("feet_y") is not None:
            px, py = float(pose["x"]), float(pose["feet_y"])
            if math.isfinite(px) and math.isfinite(py):
                for m in mobs:
                    w = m.get("world") if isinstance(m, dict) else None
                    if not (isinstance(w, (list, tuple)) and len(w) == 2):
                        continue
                    mx, my = float(w[0]), float(w[1])
                    if (math.isfinite(mx) and math.isfinite(my)
                            and abs(mx - px) <= prox_px and abs(my - py) <= self.wake_vertical_px):
                        return "proximity"
        return None

    def _update_drift(self, now: float) -> bool:
        if not self.drift_enabled or now < self._next_drift_at:
            return False
        self._next_drift_at = now + self._sampler.seconds("drift_interval", 1800.0)
        # 温和均值回归随机游走 + 随连续时长缓慢累加的疲劳偏移
        self._drift_offset = 0.65 * self._drift_offset + self.rng.gauss(0.0, 0.055)
        self._drift_offset = max(-0.08, min(0.14, self._drift_offset))
        active_h = max(0.0, (now - self._session_started - self._rest_credit_s) / 3600.0)
        fatigue = min(self.fatigue_cap, active_h * self.fatigue_per_hour)
        self.scale = max(self.scale_min, min(self.scale_max, 1.0 + fatigue + self._drift_offset))
        # 保出手速度原则：进攻首拍漂移幅度减半且封顶
        self.attack_scale = max(0.96, min(self.attack_scale_cap, 1.0 + (self.scale - 1.0) * 0.4))
        return True

    def apply_scales(self, driver=None, caster=None) -> None:
        if not self.drift_enabled:
            return
        holds = getattr(driver, "holds", None)
        if holds is not None:
            holds.scale = self.scale
        if caster is not None:
            rel = getattr(caster, "release_reaction", None)
            if rel is not None:
                rel.scale = self.scale
            react = getattr(caster, "reaction", None)
            if react is not None and getattr(react, "sampler", None) is not None:
                react.sampler.scale = self.attack_scale

    def tick(self, now: float, *, safe_to_start: bool, urgent_wake: bool,
             wake_reason: str | None = None, wave_left_s: float | None = None,
             start_pose: dict | None = None) -> list[dict]:
        """每拍更新漂移与微停顿状态，返回产生的诊断事件列表。"""
        events: list[dict] = []
        if not self.enabled:
            return events
        if self._update_drift(now):
            events.append({"timestamp": now, "kind": "rhythm_drift",
                           "scale": round(self.scale, 3), "attack_scale": round(self.attack_scale, 3)})
        if not self.breaks_enabled:
            return events
        if self._break is not None:
            if urgent_wake or now >= self._break["until"]:
                b = self._break
                self._break = None
                actual = max(0.0, now - b["started"])
                if actual >= 10.0:
                    self.note_rest(actual)
                interrupted = bool(urgent_wake and now < b["until"])
                reason = (wake_reason or "urgent") if interrupted else "natural"
                events.append({"timestamp": now, "kind": "micro_break_end", "tier": b["tier"],
                               "planned_s": round(b["planned_s"], 2), "actual_s": round(actual, 2),
                               "interrupted": interrupted, "reason": reason})
            return events
        if not safe_to_start or urgent_wake:
            self._safe_since = None
            return events
        if self._safe_since is None:
            self._safe_since = now
        if self.min_empty_s > 0 and (now - self._safe_since) < self.min_empty_s:
            return events
        want_long = now >= self._next_long_at
        want_short = now >= self._next_short_at
        if not (want_long or want_short):
            return events
        # 波次对齐：只认真正刚清完波的干净相位 [wave_min_left_s, wave_max_left_s]（避开刷怪瞬间 6.8~7.0s 的回绕区）
        if wave_left_s is not None and self.wave_min_left_s > 0:
            bad_phase = wave_left_s < self.wave_min_left_s or (
                self.wave_max_left_s > self.wave_min_left_s and wave_left_s > self.wave_max_left_s)
            if bad_phase:
                if self._break_due_since is None:
                    self._break_due_since = now
                if now - self._break_due_since < self.wave_max_wait_s:
                    return events
        self._break_due_since = None
        self._safe_since = None
        if want_long:
            tier = "long"
            dur = self._sampler.seconds("long_dur", 16.0)
            self._next_long_at = now + dur + self._sampler.seconds("long_gap", 4500.0)
            self._next_short_at = max(self._next_short_at, now + dur + self._sampler.seconds("short_gap", 960.0))
        else:
            tier = "short"
            dur = self._sampler.seconds("short_dur", 6.0)
            self._next_short_at = now + dur + self._sampler.seconds("short_gap", 960.0)
        sx = start_pose.get("x") if isinstance(start_pose, dict) else None
        sp = start_pose.get("platform") if isinstance(start_pose, dict) else None
        self._break = {
            "tier": tier, "started": now, "until": now + dur, "planned_s": dur,
            "start_x": float(sx) if sx is not None and math.isfinite(float(sx)) else None,
            "start_platform": sp,
        }
        ev = {"timestamp": now, "kind": "micro_break_start", "tier": tier, "planned_s": round(dur, 2)}
        if wave_left_s is not None:
            ev["wave_left_s"] = round(float(wave_left_s), 2)
        events.append(ev)
        return events
