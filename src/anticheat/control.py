"""控制台核心里与测谎有关的编排（从 core.py 拆出，11-27）：ConsoleCore 继承这个 mixin。

- 组装：测谎鼠标后端、跟随滤波、开局反应延迟、平时挪鼠标与光标核对（_make_idle_mouse）；
- 事件：预告/小游戏出现即松键并暂停会话，小游戏结束、通过弹窗确认后继续原会话（_on_lie_detector_event）；
- AntiCheatLoop 每轮回调：处理通过弹窗、到时恢复（_anticheat_tick）。

用到的核心成员：cfg、combat、driver、mouse、lie_detector、capture、windows、perception、runtime、remote、
emit、allowed、user_paused、_game_foreground，以及 __init__ 里建好的 _resume_* 状态。
"""
from __future__ import annotations

import logging
import time

from src.anticheat.detector import DetectionEvent
from src.input.input_driver import InputBlocked

log = logging.getLogger("src.core")


class LieDetectorControl:
    def _mouse_backend(self):
        backend = self.driver.backend
        if not hasattr(backend, "mouse_backend"):
            return None
        if self.remote:
            # PC2 的光标读不到：记住上一次发出的坐标，跨启动保留（11-25）
            return backend.mouse_backend(screen_size=self.windows.screen_size,
                                         client_origin=self.windows.client_origin,
                                         store=self.runtime / "mouse_position.json")
        return backend.mouse_backend()

    def _press_esc(self) -> bool:
        """测谎通过弹窗：通过当前键盘后端（ESP32）点按一次 ESC；未允许控制或游戏不在前台时不发。"""
        if not (self.allowed and self._game_foreground()):
            return False
        try:
            self.driver.tap("esc")
            return True
        except InputBlocked:
            return False
        except Exception:
            log.exception("测谎通过弹窗：发送 ESC 失败")
            return False

    def _make_idle_mouse(self, ac: dict):
        """测谎鼠标的开局反应延迟 + 平时定时挪鼠标（只在双机）+ 预告期间预先就位（11-25）。"""
        from src.input.humanize import HoldSampler
        reaction = ac.get("mouse_reaction_ms")
        if reaction:
            sampler = HoldSampler({"reaction": reaction}, 0.5)
            self.mouse.reaction = lambda: sampler.seconds("reaction", 0.0)
        cfg = ac.get("idle_mouse") or {}
        check = None
        backend = getattr(self.mouse, "backend", None)
        if self.remote and backend is not None and hasattr(self.windows, "latest_raw"):
            # 双机：在采集到的 PC2 整屏画面里核对光标（相对坐标鼠标只靠记账，11-26）
            from src.anticheat.cursor_check import CursorCheck
            try:
                check = CursorCheck(backend, self.windows.latest_raw)
            except ValueError as exc:
                log.error("光标核对不可用：%s", exc)
            if check is not None:
                if hasattr(backend, "locate"):
                    backend.locate = check.locate
                self.mouse.verify = lambda: check.check_async("测谎开局", min_fix_px=80)
                # 整屏找要 0.1~0.2 秒，放单独线程；准星和光标的相对位置各局不同（±30px），只在偏 >80px 时纠正，
                # 平时位置靠预告期间的手套核对保证（11-27）
        if not cfg.get("enabled", True) or backend is None:
            return None
        from src.anticheat.idle_mouse import IdleMouse

        def player_screen():
            latest = self.perception.latest
            feet = getattr(getattr(latest, "self_obs", None), "feet_screen", None) if latest else None
            return None if feet is None else (float(feet[0]), float(feet[1]))

        def busy():
            confirm = getattr(self, "confirm", None)
            return (self.lie_detector.state.value != "IDLE" or self.mouse.active
                    or (confirm is not None and confirm.watching))

        def patrolling():
            combat = getattr(self, "combat", None)
            return bool(combat is not None and combat.running)

        # 平时挪动只在双机开：单机时光标就是用户自己的鼠标，Windows 能直接读到位置
        return IdleMouse(self.mouse.backend, lambda: self.windows.find() or 0,
                         lambda: self.allowed and not self.user_paused and self._game_foreground(), busy,
                         lambda: self.mouse.active, player_screen, cfg, wander=bool(self.remote), check=check,
                         patrolling=patrolling)

    @staticmethod
    def _lie_mouse_smoother(ac: dict):
        sm = ac.get("mouse_smoothing") or {}
        if not sm.get("enabled", True):
            return None
        mode = str(sm.get("mode", "human_pursuit")).lower()
        if mode == "human_pursuit":
            from src.anticheat.human_mouse import HumanPursuitFilter
            return HumanPursuitFilter()
        if mode != "one_euro":
            raise ValueError(f"未知的测谎鼠标滤波模式：{mode}")
        from src.anticheat.smoothing import OneEuroFilter2D, PursuitFilter
        return PursuitFilter(OneEuroFilter2D(float(sm.get("min_cutoff_hz", 4.0)), float(sm.get("beta", 0.02))),
                             deadzone_px=float(sm.get("deadzone_px", 1.5)),
                             still_speed=float(sm.get("still_speed", 60.0)),
                             lateral_speed=float(sm.get("lateral_speed", 0.0)),
                             moving_speed=float(sm.get("moving_speed", 120.0)),
                             entry_s=float(sm.get("entry_s", 0.0)))

    def _lie_detector_busy(self):
        """测谎预告、小游戏、确认弹窗期间为真：留证录像在此期间不写盘。"""
        return self.lie_detector.state.value != 'IDLE'

    def _on_lie_detector_event(self, event: DetectionEvent) -> None:
        """M6：测谎预告或小游戏出现即松开全部按键并暂停巡逻（会话与路线进度保留）；
        小游戏结束后点击「成功通过」弹窗的确认，再从暂停处继续同一会话。
        （11-27 删了旧的「停止会话、回到待机后按原路线重启」模式 pause_session=false。）"""
        ac = self.cfg.get("anticheat", {})
        self.emit({"type": "lie_detector", "from": event.old_state.value,
                   "state": event.state.value, "message": event.message,
                   "monotonic":event.timestamp,"transient":event.transient})
        media = getattr(self, 'detector_media', None)
        if media is not None:
            try:
                media.on_state(event.state.value, event.timestamp)
            except Exception:
                log.exception('测谎录像/提示音启动失败')
        # 预告→小游戏→通过弹窗期间战斗暂停，倒计时起人物无敌、按键已松开，位置不会变：
        # 暂停怪物检测、人物识别与小地图定位降频，省下的 CPU 给 YOLO；回到待机即恢复（离继续战斗还有 resume_delay_s）
        testing = event.state.value != "IDLE"
        perception = getattr(self, 'perception', None)
        if perception is not None:
            perception.set_lie_detector(testing, pause_mobs=ac.get("pause_mob_detection", True),
                                        tracking_fps=float(ac.get("tracking_fps_during_test", 0)))
        vision = getattr(self, 'vision', None)
        if vision is not None:
            vision.set_lie_detector(testing, float(ac.get("localization_fps_during_test", 0)))
        idle_mouse = getattr(self, "idle_mouse", None)
        if (idle_mouse is not None and event.state.value == "COUNTDOWN" and event.old_state.value == "IDLE"
                and ac.get("auto_solve", True)):
            idle_mouse.stage_async()      # 倒计时里先把鼠标挪到画面中央附近
        if event.state.value == "ACTIVE":
            self.mouse.begin()
        elif event.old_state.value == "ACTIVE":
            self.mouse.end()
        if event.should_pause_combat():
            # 测谎开始：无论是否在巡逻都先松开全部按键
            self.driver.release_all()
        confirm = getattr(self, "confirm", None)
        if (confirm is not None and event.old_state.value == "ACTIVE"
                and event.state.value == "COOLDOWN" and not event.transient):
            # 弹窗比状态机判定结束早约 0.1s 出现；从此刻开始观察并点击确认
            confirm.start(time.perf_counter())
        with self._resume_lock:
            self._pause_for_lie_detector(event, ac)

    def _pause_for_lie_detector(self, event: DetectionEvent, ac: dict) -> None:
        """预告/小游戏期间会话暂停，结束并确认弹窗后继续原会话，不重新规划路线。须持 _resume_lock 调用。"""
        state, old = event.state.value, event.old_state.value
        if event.should_pause_combat():
            self._resume_at = None
            if state == "COUNTDOWN":
                # 11-11 05:28：预告后首帧卡顿，小游戏 8 帧就被判结束、当成误触发立刻恢复，人物被冻住白跑。
                # 出过预告就一直暂停，直到真正完成一局小游戏，或预告后 announce_hold_s 秒仍没有小游戏
                self._announce_hold_until = time.perf_counter() + float(ac.get("announce_hold_s", 30.0))
            if ac.get("stop_combat", True) and self.combat.running and not self._paused_by_detector:
                self._paused_by_detector = self.combat.pause("lie_detector_pause")
            return
        if old == "ACTIVE" and state == "COOLDOWN" and not event.transient:
            self._announce_hold_until = None      # 真正完成了一局，之后按正常流程恢复
        if not self._paused_by_detector:
            return
        held = getattr(self, "_announce_hold_until", None) is not None
        if old == "ACTIVE" and event.transient:
            if held:
                log.warning("[M6] 预告后的小游戏刚开始就中止，保持暂停继续找小游戏（最多到预告后 %.0f 秒）",
                            float(ac.get("announce_hold_s", 30.0)))
                return
            # 无预告的瞬时误触发：原会话、路线进度和统计原样继续
            self._paused_by_detector = False
            if self.combat.resume():
                self.emit({"type": "lie_detector_resume", "ok": True, "transient": True})
            return
        if state == "IDLE" and held:
            if old == "COUNTDOWN":
                log.warning("[M6] 预告后没有认出小游戏，保持暂停继续找（最多到预告后 %.0f 秒）",
                            float(ac.get("announce_hold_s", 30.0)))
            return
        if state == "IDLE":
            if not ac.get("auto_resume", True):
                self._paused_by_detector = False
                self.combat.stop_session("lie_detector_active")
                return
            self._resume_at = time.perf_counter() + float(ac.get("resume_delay_s", 2.0))

    def _anticheat_tick(self) -> None:
        """AntiCheatLoop 每轮调用：先处理测谎通过弹窗，再到时继续被测谎暂停的会话。"""
        if not LieDetectorControl._confirm_tick(self):
            return   # 弹窗还在：确认完成前不恢复，否则角色动不了、弹窗也挡住人物识别
        with self._resume_lock:
            hold = getattr(self, "_announce_hold_until", None)
            if hold is not None and not self.lie_detector.is_active() and time.perf_counter() >= hold:
                # 预告后一直没有完成小游戏：不再等，按正常流程恢复
                self._announce_hold_until = None
                if self._paused_by_detector and self._resume_at is None:
                    ac = self.cfg.get("anticheat", {})
                    log.warning("[M6] 预告后 %.0f 秒内没有完成小游戏，恢复巡逻", float(ac.get("announce_hold_s", 30.0)))
                    self._resume_at = time.perf_counter()
            if self._resume_at is None or self.lie_detector.is_active():
                return
            if time.perf_counter() < self._resume_at:
                return
            self._resume_at = None
            if not self._paused_by_detector:
                return
            self._paused_by_detector = False
            ok = self.combat.resume()
            route = getattr(self.combat, "route_source", None)
        log.warning("[M6] 测谎结束，%s", "继续原巡逻会话" if ok else "原会话已结束，不再恢复")
        self.emit({"type": "lie_detector_resume", "ok": ok, "strategy": self.combat.strategy,
                   "route": route if isinstance(route, str) else None,
                   **({} if ok else {"error": "会话已停止"})})

    def _confirm_tick(self) -> bool:
        """测谎通过弹窗：观察中点击确认（最多 confirm_clicks 次）。返回是否已无待处理弹窗。"""
        confirm = getattr(self, "confirm", None)
        if confirm is None or not confirm.watching:
            return True
        packet = self.capture.get_frame()
        result = confirm.tick(packet.image if packet is not None else None, time.perf_counter())
        if result is None:
            return False
        if result != "timeout":
            log.warning("[M6] 测谎通过弹窗：%s（%s）", result,
                        ("已按 ESC" if confirm.esc_sent else "未按 ESC") if confirm.method == "esc"
                        else f"点击 {confirm.clicks} 次")
        self.emit({"type": "lie_detector_confirm", "result": result, "clicks": confirm.clicks,
                   "method": confirm.method, "esc": confirm.esc_sent})
        delay = float(self.cfg.get("anticheat", {}).get("confirm_resume_delay_s", 0.5))
        with self._resume_lock:
            if self._resume_at is not None:
                # 弹窗关闭后稍等界面恢复再继续
                self._resume_at = max(self._resume_at, time.perf_counter() + delay)
        return True

    def _cancel_lie_detector_resume(self) -> None:
        with self._resume_lock:
            self._resume_at = None
            self._paused_by_detector = False
            self._announce_hold_until = None

    def cancel_auto_resume(self) -> dict:
        with self._resume_lock:
            paused = self._paused_by_detector
            self._cancel_lie_detector_resume()
        if paused and self.combat.running:
            # 取消恢复 = 结束被测谎暂停的会话，否则会一直停在暂停状态
            self.combat.stop_session('auto_resume_cancelled')
        if paused:
            self.emit({'type': 'lie_detector_resume', 'ok': False, 'cancelled': True})
        return {'cancelled': True, 'pending_was': paused}

    def resume_status(self) -> dict:
        with self._resume_lock:
            paused = self._paused_by_detector
            route = getattr(self.combat, 'route_source', None) if paused else None
            return {'pending': paused,
                    'in_s': max(0., self._resume_at-time.perf_counter()) if self._resume_at is not None else None,
                    'strategy': self.combat.strategy if paused else None,
                    'route': route if isinstance(route, str) else None}
