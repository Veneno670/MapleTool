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
        return backend.mouse_backend(screen_size=self.windows.screen_size,
                                     client_origin=self.windows.client_origin,
                                     store=self.runtime / "mouse_position.json")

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
        if backend is not None and hasattr(self.windows, "latest_raw"):
            # 双机：在采集到的 PC2 整屏画面里核对光标（相对坐标鼠标只靠记账，11-26）
            from src.anticheat.cursor_check import CursorCheck
            try:
                check = CursorCheck(backend, self.windows.latest_raw)
            except ValueError as exc:
                log.error("光标核对不可用：%s", exc)
            if check is not None:
                if hasattr(backend, "locate"):
                    backend.locate = check.locate

                def verify_on_open():
                    im = getattr(self, "idle_mouse", None)
                    verified_at = getattr(im, "stage_verified_at", -1e9) if im is not None else -1e9
                    if time.perf_counter() - verified_at < 6.0 and check.misses == 0 and not check.suspect:
                        return
                    check.check_async("测谎开局", min_fix_px=80)

                self.mouse.verify = verify_on_open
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
                    or self._resume_at is not None
                    or (confirm is not None and confirm.watching))

        def patrolling():
            combat = getattr(self, "combat", None)
            return bool(combat is not None and combat.running and not getattr(combat, "paused", False)
                        and self._resume_at is None)

        # 防三只手：任一键盘按键（攻击/瞬移/方向/ESC）按下或刚松开静默窗口内禁止平时挪鼠标；挪动中途按任何键立即停手
        quiet_cfg = cfg.get("hand_quiet_s", (0.8, 1.3, 2.5))
        quiet_sampler = HoldSampler({"quiet": tuple(float(v) * 1000.0 for v in quiet_cfg)}, 0.5) if isinstance(quiet_cfg, (list, tuple)) and len(quiet_cfg) == 3 else None
        quiet_state = {"last_act": float("-inf"), "need": 1.3}

        from src.input.input_driver import MOVEMENT_KEYS

        def keyboard_active():
            return bool(self.driver.active)

        def movement_active():
            return bool(self.driver.active & MOVEMENT_KEYS)

        def keyboard_busy():
            if self.driver.active:
                return True
            last_act = getattr(self.driver, "last_activity_at",
                               getattr(self.driver, "last_movement_at", float("-inf")))
            if last_act != quiet_state["last_act"]:
                quiet_state["last_act"] = last_act
                quiet_state["need"] = (quiet_sampler.seconds("quiet", 1.3)
                                       if quiet_sampler is not None else float(quiet_cfg or 0.0))
            return (time.perf_counter() - last_act) < quiet_state["need"]

        def wave_left():
            combat = getattr(self, "combat", None)
            fn = getattr(combat, "wave_left_s", None) if combat is not None else None
            return fn() if fn is not None else None

        def long_break():
            combat = getattr(self, "combat", None)
            fn = getattr(combat, "long_break_state", None) if combat is not None else None
            return fn() if fn is not None else None

        return IdleMouse(self.mouse.backend, lambda: 0,
                         lambda: self.allowed and not self.user_paused and self._game_foreground(), busy,
                         lambda: self.mouse.active, player_screen, cfg, wander=True, check=check,
                         patrolling=patrolling, keyboard_busy=keyboard_busy, keyboard_active=keyboard_active,
                         movement_active=movement_active, wave_left=wave_left, long_break=long_break)

    @staticmethod
    def _lie_mouse_smoother(ac: dict):
        sm = ac.get("mouse_smoothing") or {}
        if not sm.get("enabled", True):
            return None
        mode = str(sm.get("mode", "clean_follow")).lower()
        if mode == "clean_follow":
            from src.anticheat.clean_follow import CleanFollowFilter
            return CleanFollowFilter(q=float(sm.get("clean_q", 150.0)), r=float(sm.get("clean_r", 6.0)),
                                     follow_w=float(sm.get("follow_w", 60.0)),
                                     jump_px=float(sm.get("jump_px", 60.0)),
                                     jump_confirm=int(sm.get("jump_confirm", 3)),
                                     jump_hold_s=float(sm.get("jump_hold_s", 0.15)),
                                     unsure_gate=bool(sm.get("unsure_gate", True)),
                                     unsure_spread_px=float(sm.get("unsure_spread_px", 20.0)),
                                     unsure_conf=float(sm.get("unsure_conf", 0.5)),
                                     unsure_hold_s=float(sm.get("unsure_hold_s", 0.5)),
                                     still_px=float(sm.get("still_px", 3.0)),
                                     still_window_s=float(sm.get("still_window_s", 4.0)),
                                     human_habit=bool(sm.get("human_habit", True)),
                                     pause_scale=float(sm.get("pause_scale", 1.0)),
                                     stroke_tempo=float(sm.get("stroke_tempo", 1.0)),
                                     bow_scale=float(sm.get("bow_scale", 1.0)))
        if mode == "human_pursuit":
            from src.anticheat.human_mouse import HumanPursuitFilter
            return HumanPursuitFilter()
        raise ValueError(f"未知的测谎鼠标滤波模式：{mode}")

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
            # 测谎开始：常规场景按错峰顺序逐键松开，避免多键在同一 1ms USB 帧内齐清（H9）
            getattr(self.driver, "release_soft", self.driver.release_all)()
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
            undo = getattr(self.combat, "undo_transient_lie_detector", None)
            if callable(undo):
                undo()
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
            self._resume_at = time.perf_counter() + LieDetectorControl._sample_resume_delay(self, ac)

    @staticmethod
    def _sample_resume_delay(owner, ac: dict) -> float:
        from src.input.humanize import HoldSampler
        raw = ac.get("resume_delay_s", 2.0)
        if isinstance(raw, (list, tuple)) and len(raw) == 3:
            lo, med, hi = (float(v) for v in raw)
            if hi <= lo:
                return max(0.0, med)
            key = (lo, med, hi)
            sampler = getattr(owner, "_idle_resume_sampler", None)
            if sampler is None or getattr(sampler, "_cfg_key", None) != key:
                sampler = HoldSampler({"resume": (lo * 1000.0, med * 1000.0, hi * 1000.0)}, 0.5)
                sampler._cfg_key = key
                owner._idle_resume_sampler = sampler
            return sampler.seconds("resume", med)
        base = max(0.0, float(raw))
        if base <= 0.0:
            return 0.0
        extra_cfg = ac.get("resume_delay_extra_s")
        if isinstance(extra_cfg, (list, tuple)) and len(extra_cfg) == 3 and float(extra_cfg[2]) > float(extra_cfg[0]):
            key = tuple(float(v) for v in extra_cfg)
            sampler = getattr(owner, "_idle_resume_extra_sampler", None)
            if sampler is None or getattr(sampler, "_cfg_key", None) != key:
                sampler = HoldSampler({"resume_extra": tuple(v * 1000.0 for v in key)}, 0.5)
                sampler._cfg_key = key
                owner._idle_resume_extra_sampler = sampler
            return base + sampler.seconds("resume_extra", key[1])
        return base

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
        """测谎通过弹窗：观察中按 ESC 确认（含 1 次重试）。若弹窗始终关不掉，立即停巡逻并推送告警！"""
        confirm = getattr(self, "confirm", None)
        if confirm is None or not confirm.watching:
            return True
        packet = self.capture.get_frame()
        result = confirm.tick(packet.image if packet is not None else None, time.perf_counter())
        if result is None:
            return False
        attempts = getattr(confirm, "esc_attempts", int(bool(confirm.esc_sent)))
        if result != "timeout":
            log.warning("[M6] 测谎通过弹窗：%s（ESC 发送 %d 次）", result, attempts)
        if result == "unconfirmed":
            log.error("[M6] 测谎通过弹窗连续按 ESC 仍未关闭，停止巡逻并告警，绝不隔着模态框盲跑！")
            self._cancel_lie_detector_resume()
            if self.combat.running:
                self.combat.stop_session("lie_confirm_unconfirmed")
            self.emit({"type": "lie_detector_confirm", "result": result,
                       "method": "esc", "esc": confirm.esc_sent, "attempts": attempts, "stopped": True})
            return False
        self.emit({"type": "lie_detector_confirm", "result": result,
                   "method": "esc", "esc": confirm.esc_sent, "attempts": attempts})
        raw_delay = self.cfg.get("anticheat", {}).get("confirm_resume_delay_s", [0.75, 1.05, 2.2])
        if isinstance(raw_delay, (list, tuple)) and len(raw_delay) == 3:
            sampler = getattr(self, "_confirm_resume_sampler", None)
            if sampler is None:
                from src.input.humanize import HoldSampler
                sampler = HoldSampler({"resume": tuple(float(v) * 1000.0 for v in raw_delay)}, 0.5)
                self._confirm_resume_sampler = sampler
            delay = sampler.seconds("resume", float(raw_delay[1]))
        else:
            delay = float(raw_delay)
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
        confirm = getattr(self, "confirm", None)
        if confirm is not None:
            confirm.cancel()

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
