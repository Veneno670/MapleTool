"""CombatLoop 的会话生命周期：启动（请求登记、前置检查、状态初始化）、停止、暂停/恢复、门控与状态快照。"""
from dataclasses import asdict
from datetime import datetime
import logging
import time

from src.bridge.actions import ExecutorBusy
from src.combat.action_result import OUTCOMES
from src.combat.models import CombatStats
from src.combat.targeting import can_attack
from src.player.contract import TrackingContext

# 与 CombatLoop 共用记录器名，控制台日志的来源显示不变。
log = logging.getLogger('src.combat.loop')


class SessionMixin:
    """会话生命周期：启动（请求登记、前置检查、状态初始化）、停止、暂停/恢复、门控与状态快照。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def cancel_start(self, request_id):
        if type(request_id) is not int or request_id < 0:
            raise ValueError('启动请求编号必须为非负整数')
        with self._lock:
            self._cancelled_through = max(self._cancelled_through, request_id)
            if self._latest_start_request <= request_id:
                if self.running or not self.stop_reason:
                    self.stop_session('start_cancelled')
                else:
                    self._start_generation += 1

    def start_session(self, approved=False, strategy=None, route=None, *, request_id=None):
        if approved is not True:
            raise ValueError('必须显式 approved=true')
        if strategy not in (None, 'sweep'):
            raise ValueError('未知combat strategy：只支持 sweep')
        generation = self._register_start_request(request_id)
        if generation is None:
            return {'running': False, 'stop_reason': 'start_cancelled'}
        route_source = route      # 原始来源：状态与测谎恢复事件里报告路线名
        with self._lock:
            if self.running:
                return self.status()
        # 首次规划不持会话锁；期间 tick/status/stop 仍可正常响应。
        prepared = self._prepare_sweep() if route is None else self._prepare_patrol_route(route)
        with self._lock:
            if self._start_cancelled(request_id, generation):
                return {'running': False, 'stop_reason': 'start_cancelled'}
            if self.running:
                return self.status()
            self._claim_control()
            try:
                directory = self.core.runtime/'combat'
                directory.mkdir(parents=True, exist_ok=True)
                self._init_sweep_session(prepared, route_source)
                self._reset_session_state(directory)
                self._record_session_start()
                return self.status()
            except Exception:
                self._release_control()
                raise

    def _register_start_request(self, request_id):
        """登记启动请求；已被取消或被更新请求取代时返回 None，否则返回当前会话代号。"""
        with self._lock:
            if request_id is not None:
                if type(request_id) is not int or request_id < 0:
                    raise ValueError('启动请求编号必须为非负整数')
                if request_id <= max(self._cancelled_through, self._latest_start_request):
                    return None
                self._latest_start_request = request_id
            return self._start_generation

    def _start_cancelled(self, request_id, generation):
        """路线准备（不持锁）期间请求是否已取消；会话被停止或重启则抛 ExecutorBusy。须持锁调用。"""
        if request_id is not None and (request_id <= self._cancelled_through
                or request_id != self._latest_start_request
                or generation != self._start_generation):
            return True
        if generation != self._start_generation:
            raise ExecutorBusy('路线准备期间会话已停止或重新启动')
        return False

    def _claim_control(self):
        """启动前置检查并占用共享控制锁；不满足条件时抛出中文原因。须持锁调用。"""
        if self.worker and self.worker.is_alive():
            raise ExecutorBusy('停止中的战斗动作尚未退出')
        self._poll_worker(time.perf_counter())
        ready = self.core.allowed and (self.core._game_foreground() if hasattr(self.core, '_game_foreground')
                                      else self.core._gate())
        detector = getattr(self.core, 'lie_detector', None)
        if detector is not None and detector.is_active():
            raise RuntimeError('测谎期间不能启动巡逻')
        if not ready or self.core.motion is None or self.core.navigator is None:
            raise RuntimeError('需允许控制、采集画面就绪及有效 M3 导航')
        if getattr(self.core,'character_ready',True) is False:
            raise RuntimeError('当前角色缺少名牌或称号模板，请截取模板并重启')
        if not self.core.executor._busy.acquire(blocking=False):
            raise ExecutorBusy('已有动作在执行')
        self._owns_control = True

    def _init_sweep_session(self, prepared, route_source):
        """按准备好的路线建立本次会话：统计、路线进度、单平台/双平台追怪与吃花。"""
        self.route_source = route_source
        self._custom_route = None
        self._anchor = self._single = self._flower = self._multi_flower = None
        self._multi_chase_session = None
        self._multi_clear_since = None
        self.spawns, self.sweep, _ = prepared
        if not self.sweep.points:
            raise RuntimeError('地图没有可用怪物巡逻点')
        self.stats = CombatStats(session_start=time.time())
        self._visited_platforms = set()
        self._visited_points = set()
        self._last_cast_time = self.caster.last_cast_time
        initial = self.core.perception_status()
        self._session_started = self._progress = time.perf_counter()
        self._status_now = self._session_started
        rhythm = getattr(self, '_rhythm', None)
        if rhythm is not None:
            rhythm.reset(self._session_started)
            rhythm.apply_scales(self.core.driver, self.caster)
        self.last_tick_ms = self.max_tick_ms = 0.
        self.max_tick_phases_ms = {}
        self.last_tick_profile = {}
        self.max_tick_profile = {}
        self._sweep_attributed_kills = 0
        self._select_sweep_skill()
        self._custom_route = getattr(self.sweep, 'patrol_route', None)
        single_plan = getattr(self.sweep, 'single_plan', None)
        multi_flower = getattr(self.sweep, 'multi_flower', None)
        if single_plan is not None:
            from src.combat.patrol.single import SinglePlatformPatrol
            self._single = SinglePlatformPatrol(single_plan, self.cfg, self._session_started)
            if getattr(single_plan, 'station_note', ''):
                log.warning('单平台站点：%s', single_plan.station_note)
            elif getattr(single_plan, 'point_source', '') == 'spawn_avoid':
                log.info('单平台站点：刷新点中点 %.1f 挪到 %.1f（离刷新点 %spx，容差 ±%.0fpx）',
                         single_plan.spawn_center_x, single_plan.point.x,
                         '无' if single_plan.spawn_clearance_px is None else f'{single_plan.spawn_clearance_px:.0f}',
                         single_plan.tolerance_px)
            self._anchor = self._single if self._single.anchor_on else None
            self.sweep.precise_arrival = True
            if single_plan.flower:
                from src.combat.flower import FlowerSchedule
                self._flower = FlowerSchedule(single_plan.flower, self._session_started)
        elif self._custom_route and self._custom_route.get('patrol_mode') == 'multi':
            from src.combat.chase import ChaseSession
            self._multi_chase_session = ChaseSession(self.cfg)
            if multi_flower:
                from src.combat.flower import FlowerSchedule
                self._multi_flower = dict(multi_flower, arrived=False)
                self._flower = FlowerSchedule(multi_flower['opts'], self._session_started)
        navigator = getattr(self.core, 'navigator', None)
        if navigator is not None:
            navigator.avoid_mobs = self._anchor is not None
        if not initial.get('stale', True) and not initial.get('error') and can_attack(initial):
            self.sweep.start(initial['pose'])
        self._patrol_reset(initial.get('pose', {}))
        self._sweep_kind = None
        self._sweep_hold_until = self._sweep_no_stop_until = None
        self._sweep_failures = 0
        self._sweep_counts = {'walking_casts': 0, 'stationary_casts': 0, 'stop_casts': 0}
        self._action_outcomes = {}       # 本会话动作结果：done / interrupted / failed 各几次
        self._sweep_still = self._sweep_jump_at = None
        self._sweep_ungrounded_since = None

    def _reset_session_state(self, directory):
        """通用会话状态清零并进入运行；新会话代号使旧的启动请求失效。"""
        self._session_ended = None
        self._perception_diagnostic = {}
        self._kills = set()
        self._last_signature = None
        self._motion_goal = self._motion_best = self._motion_pose_t = None
        self.last_motion_progress = None
        self.events.clear()
        self.stop_reason, self.state, self.running = '', 'running', True
        self.paused = self._paused_at = None
        self._start_generation += 1
        self._action_cancel.clear()
        self.core.executor.cancel.clear()
        self._log_path = directory/f'{datetime.now():%Y%m%d-%H%M%S-%f}-events.jsonl'
        self.recovery.reset('session_start')
        self._return_meter.reset()
        self._anchor_stalls, self._anchor_walk_retry_at = 0, 0.
        self._step_drop = None
        self._dead_tracks = {}
        self._hurt = {}
        self._hurt_out_since = {}
        self._hurt_out_need = {}
        self._hurt_min_hold_cache = None
        self._hurt_step_at = -1e9
        self._hurt_step_targets = frozenset()
        self._sweep_unstick_need_s = None
        self._hold_progress_at = None
        self._hold_kills = 0
        self._hold_hp_drop_seen = False
        self._hold_min_hp = {}
        self._hold_seen_ids = set()
        self._vanish_candidates = {}
        self._recent_kill_spots.clear()
        self._session_lie_detectors = 0
        self._session_recoveries = 0
        self._session_recovery_episodes = set()

    def _record_session_start(self):
        from src.perception.mob_yolo import mob_backend
        engine = getattr(getattr(self.core, 'perception', None), 'engine', None)
        backend = mob_backend(getattr(engine, 'mobs', None)) if engine is not None else None
        skill_name = self.caster.skill_name
        skill_cfg = (self.cfg.get('skills') or {}).get(skill_name) or {}
        self._record({
            'timestamp': self._session_started, 'kind': 'session_start', 'strategy': self.strategy,
            'map_id': str(self.cfg.get('bot', {}).get('map_id', '')),
            'character': self.cfg.get('character', {}).get('name', ''),
            'skill': skill_name,
            'cast_recovery_ms': round(self.caster.recovery_s() * 1000, 1),
            'skill_box': skill_cfg.get('lt', None),
            'mob_backend': backend,
            'max_unhittable_s': self.cfg.get('sweep', {}).get('max_unhittable_s'),
            'route': self.route_source if isinstance(self.route_source, str) else getattr(self.route_source, 'name', None),
        })
        self._record({'timestamp': self._session_started, 'kind': 'sweep_route_selected',
                      **self.sweep.status()})

    def stop_session(self, reason='user_stop', emergency=False):
        with self._lock:
            self._release_cast('session_stop')
            self._cancelled_through = max(self._cancelled_through, self._latest_start_request)
            self._start_generation += 1
            was_running = self.running
            if was_running:
                self._session_ended = time.perf_counter()
            self.running, self.stop_reason = False, reason
            self.paused = self._paused_at = None
            self.state = 'emergency' if emergency else 'stopped'
            self.recovery.reset(reason)
            navigator = getattr(self.core, 'navigator', None)
            if navigator is not None:
                navigator.avoid_mobs = False
            if self._owns_control:
                self._action_cancel.set()
                self.core.executor.cancel.set()
                if emergency:
                    self.core.driver.release_all()
                else:
                    getattr(self.core.driver, 'release_soft', self.core.driver.release_all)()
            if was_running:
                ended = self._session_ended
                duration_s = (max(0.0, ended - self._session_started)
                              if self._session_started is not None else 0.0)
                lie_count = getattr(self, '_session_lie_detectors', 0)
                if reason == 'lie_detector_active' and lie_count == 0:
                    lie_count = 1
                recovery_count = getattr(self, '_session_recoveries', 0)
                from src.common.bark import format_stop_summary, is_manual
                summary = format_stop_summary(duration_s, reason, lie_count, recovery_count)
                for episode in self._return_meter.finish(ended, reason):
                    self._record(episode)
                self._record({'timestamp': ended, 'kind': 'session_stop', 'reason': reason,
                              'duration_s': round(duration_s, 1),
                              'lie_detectors': lie_count,
                              'recoveries': recovery_count,
                              'summary': summary,
                              'actions': {k: self._action_outcomes.get(k, 0) for k in OUTCOMES}})
                (log.info if is_manual(reason) else log.warning)('本次巡逻小结：%s', summary)
            self._release_control()
            return self.status()

    def pause(self, reason):
        """暂停运行中的会话：取消当前动作、松开按键，会话与路线进度保留。返回是否暂停。"""
        with self._lock:
            if not self.running or self.paused:
                return False
            self.paused, self._paused_at = reason, time.perf_counter()
            self._release_cast('pause', self._paused_at)
            self.state = 'paused'
            self._cancel_action(reason)
            getattr(self.core.driver, 'release_soft', self.core.driver.release_all)()
            self.recovery.freeze(self._paused_at)
            if reason == 'lie_detector_pause':
                self._session_lie_detectors = getattr(self, '_session_lie_detectors', 0) + 1
            self._record({'timestamp': self._paused_at, 'kind': 'session_pause', 'reason': reason})
            return True

    def undo_transient_lie_detector(self):
        """瞬时误触发自动恢复时回退本次测谎计数。"""
        with self._lock:
            if getattr(self, '_session_lie_detectors', 0) > 0:
                self._session_lie_detectors -= 1

    def resume(self, now=None):
        """从暂停继续同一会话；感知/进度计时从现在重新起算，暂停时长不算作超时。"""
        with self._lock:
            if not self.running or not self.paused:
                return False
            now = time.perf_counter() if now is None else now
            self._record({'timestamp': now, 'kind': 'session_resume', 'reason': self.paused,
                          'paused_s': round(now-self._paused_at, 3)})
            rhythm = getattr(self, '_rhythm', None)
            if rhythm is not None and self._paused_at is not None:
                rhythm.note_rest(now - self._paused_at)
            self.paused = self._paused_at = None
            self.state = 'running'
            self._progress = now
            # 出手延迟从恢复时刻算起：暂停期间怪进框不算反应慢（11-01 实测失焦暂停被记成 6.3s）
            self._cast_allowed_since = now
            self._patrol_off_since = None
            self.recovery.thaw(now)
            return True

    def _check_gate(self, now):
        """急停/关闭允许控制立即停止；采集卡短暂丢失客户区则暂停会话，focus_resume_s 内恢复即原路线继续。"""
        core = self.core
        if core.executor.cancel.is_set() or not getattr(core, 'allowed', True):
            self.stop_session('external_stop_or_focus_lost'); return
        if getattr(core, 'user_paused', False) is True:
            if self.paused is None:
                self.pause('user_pause')
            elif self.paused == 'focus_lost':
                with self._lock:
                    if self.paused == 'focus_lost':
                        self.paused = 'user_pause'
                        self._record({'timestamp': now, 'kind': 'session_pause', 'reason': 'user_pause'})
            return
        if self.paused == 'user_pause':
            self.resume(now)
        foreground = core._game_foreground() if hasattr(core, '_game_foreground') else core._gate()
        if not foreground:
            if self.paused is None:
                self.pause('focus_lost')
            elif self.paused == 'focus_lost' and now-self._paused_at >= float(self.cfg['combat'].get('focus_resume_s', 30.)):
                self.stop_session('external_stop_or_focus_lost')
        elif self.paused == 'focus_lost':
            self.resume(now)

    def tracking_context(self) -> TrackingContext:
        """本帧跟踪上下文（06B §9.2）。"""
        with self._lock:
            session = self._start_generation
            if not self.running:
                return TrackingContext('idle', session)
            if self.paused:
                return TrackingContext('paused', session)
            if self.recovery.state == 'active':
                return TrackingContext('recovering', session)
            anchor = self._anchor
            if anchor is not None and anchor.state == 'hold':
                point = anchor.plan.point
                return TrackingContext('stationary', session,
                                       (point.platform_id, float(anchor.anchor_x),
                                        float(anchor.plan.tolerance_px)))
            return TrackingContext('patrol', session)

    def status(self):
        with self._lock:
            stats = asdict(self.stats) if self.stats else None
            if stats and getattr(self, '_session_started', None) is not None:
                stats['platforms_visited'] = len(self._visited_platforms)
                end = self._session_ended if self._session_ended is not None else time.perf_counter()
                elapsed = max(0., end-self._session_started)
                stats['avg_kills_per_minute'] = stats['total_kills']*60/elapsed if elapsed > 0 else 0.
            points = list(self.sweep.main) if self.sweep else []
            cur_pt = self.sweep.current if self.sweep and points else None
            combat_state = ('attack' if self.caster.holding
                            else 'cooldown' if (self.caster.last_cast_time is not None and not self.caster.ready())
                            else 'idle')
            return {'running': self.running, 'state': self.state, 'stop_reason': self.stop_reason,
                    'attack_mode': 'hold' if self.caster.hold_mode else 'tap',
                    'attack_key_held': self.caster.holding,
                    'paused': self.paused,
                    'focus_remaining_s': (max(0., float(self.cfg['combat'].get('focus_resume_s', 30.))
                                              - (time.perf_counter()-self._paused_at))
                                          if self.paused == 'focus_lost' and self._paused_at is not None else None),
                    'combat_state': combat_state,
                    'patrol_state': 'combat',
                    'current_target': None,
                    'current_platform': cur_pt.platform_id if cur_pt else None,
                    'stats': stats,
                    'action_running': bool(self.worker and self.worker.is_alive()),
                    'route': [{'platform_id': p.platform_id, 'x': p.x, 'density': 0,
                               'spawn_xs': [], 'transit': False} for p in points],
                    'visited': sorted(self._visited_platforms),
                    'skipped': [],
                    'route_index': self.sweep.index if self.sweep else None,
                    'visited_points': sorted(self._visited_points),
                    'skipped_points': [],
                    'covered_spawn_count': 0,
                    'planned_spawn_count': 0,
                    'planned_spawn_points': 0,
                    'visited_spawn_points': 0,
                    'last_tick_ms': round(self.last_tick_ms, 3), 'max_tick_ms': round(self.max_tick_ms, 3),
                    'last_tick_phases_ms': self.last_tick_phases_ms,
                    'max_tick_phases_ms': self.max_tick_phases_ms,
                    'last_tick_profile': self.last_tick_profile,
                    'max_tick_profile': self.max_tick_profile,
                    'tick_profile_enabled': bool(self.cfg['combat'].get('profile_tick_details', False)),
                    'last_motion_progress': self.last_motion_progress,
                    'event_log': str(self._log_path) if self._log_path else None,
                    'event_log_dropped': self._event_log.dropped,
                    'event_log_errors': self._event_log.errors,
                    'events': list(self.events)[-20:], 'mode': self.mode, 'strategy': self.strategy,
                    'recovery': self.recovery.status().brief(),
                    **({'sweep': dict(self.sweep.status(), **self._sweep_counts,
                                      **self._sweep_extra_status(),
                                      holding=self._sweep_hold_until is not None,
                                      **({'patrol_route': self._patrol_route_status()}
                                         if self._custom_route else {}),
                                      flow_coast_px=round(self._sweep_coast.value, 2),
                                      flow_coast_samples=self._sweep_coast.samples)}
                       if self.sweep else {})}
