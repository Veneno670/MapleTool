"""CombatLoop 的会话生命周期：启动（请求登记、前置检查、状态初始化）、停止、暂停/恢复、门控与状态快照。"""
from dataclasses import asdict
from datetime import datetime
import logging
import time

from src.bridge.actions import ExecutorBusy
from src.combat.fsm import CombatFSM, CombatState
from src.combat.patrol.progress import PatrolPoint, PlatformPatrolFSM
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
                    # Invalidate in-flight preparation without overwriting the
                    # reason/state of an explicit stop that already completed.
                    self._start_generation += 1

    def start_resume_session(self, *, strategy, route, cancel_event):
        return self.start_session(True,strategy=strategy,route=route,cancel_event=cancel_event)

    def cancel_resume_start(self, cancel_event):
        with self._lock:
            if cancel_event is not None and self._auto_resume_cancel_event is cancel_event:
                self.stop_session('auto_resume_cancelled')

    def start_session(self, approved=False, strategy=None, route=None, *, request_id=None, cancel_event=None):
        if approved is not True:
            raise ValueError('必须显式 approved=true')
        if strategy not in (None, 'sweep'):
            raise ValueError('未知combat strategy：只支持 sweep')
        generation = self._register_start_request(request_id, cancel_event)
        if generation is None:
            return {'running': False, 'stop_reason': 'start_cancelled'}
        route_source = route      # 原始来源供测谎后恢复同一路线
        with self._lock:
            if self.running:
                return self.status()
        # 首次规划和磁盘缓存不持会话锁；期间tick/status/stop仍可正常响应。
        prepared = self._prepare_sweep() if route is None else self._prepare_patrol_route(route)
        with self._lock:
            if self._start_cancelled(request_id, cancel_event, generation):
                return {'running': False, 'stop_reason': 'start_cancelled'}
            if self.running:
                return self.status()
            self._claim_control()
            try:
                directory = self.core.runtime/'combat'
                directory.mkdir(parents=True, exist_ok=True)
                self._init_sweep_session(prepared, route_source)
                self._reset_session_state(directory, cancel_event)
                self._record_session_start()
                return self.status()
            except Exception:
                self._release_control()
                raise

    def _register_start_request(self, request_id, cancel_event):
        """登记启动请求；已被取消或被更新请求取代时返回 None，否则返回当前会话代号。"""
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if request_id is not None:
                if type(request_id) is not int or request_id < 0:
                    raise ValueError('启动请求编号必须为非负整数')
                if request_id <= max(self._cancelled_through, self._latest_start_request):
                    return None
                self._latest_start_request = request_id
            return self._start_generation

    def _start_cancelled(self, request_id, cancel_event, generation):
        """路线准备（不持锁）期间请求是否已取消；会话被停止或重启则抛 ExecutorBusy。须持锁调用。"""
        if cancel_event is not None and cancel_event.is_set():
            return True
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
            raise RuntimeError('需允许控制、游戏前台及有效 M3 导航')
        if getattr(self.core,'character_ready',True) is False:
            raise RuntimeError('当前角色缺少名牌或称号模板，请截取模板并重启')
        if not self.core.executor._busy.acquire(blocking=False):
            raise ExecutorBusy('已有动作在执行')
        self._owns_control = True

    def _init_sweep_session(self, prepared, route_source):
        """按准备好的路线建立本次会话：统计、路线进度、定点、自适应塔楼与扫荡计数。"""
        self.route_source = route_source
        self._custom_route = None
        self._anchor = self._single = self._flower = None
        self.spawns, self.sweep, prepared_costs = prepared
        route = [PatrolPoint(p.platform_id, p.x, 0) for p in self.sweep.points]
        if not route:
            raise RuntimeError('地图没有可用怪物巡逻点')
        # 战斗状态机只作统计与冷却计时（击杀、施法次数、上次施法时间）。
        self.fsm = CombatFSM(self.core.motion.graph, self.cfg)
        initial = self.core.perception_status()
        # 路线进度沿用巡逻状态机记录（到达点、索引、访问）。
        self.patrol = PlatformPatrolFSM(route, self.cfg, self.core.motion.graph)
        self.fsm.last_cast_time = self.caster.last_cast_time
        if self.caster.last_cast_time is not None and not self.caster.ready():
            self.fsm.state = CombatState.COOLDOWN
        self.fsm.stats.session_start = time.time()
        self._session_started = self._progress = time.perf_counter()
        self._status_now = self._session_started
        # B11按本次会话计量，旧会话的启动峰值不能污染新一轮实测。
        self.last_tick_ms = self.max_tick_ms = 0.
        self.max_tick_phases_ms = {}
        self.last_tick_profile = {}
        self.max_tick_profile = {}
        self.memory = None
        self.costs = prepared_costs
        self._sweep_learning = None
        if self.costs:
            from src.combat.sweep.learning import SweepLearning
            self._sweep_learning = SweepLearning(self.costs, self.cfg)
        self._sweep_rebuild = self._sweep_rebuilt = None
        self._sweep_adaptive = None
        self._sweep_attributed_kills = 0
        self._sweep_seen_laps = self._sweep_seen_towers = 0
        self._select_sweep_skill()
        self.sweep_hazards = getattr(self.sweep, 'hazard_store', None)
        self._sweep_occluded_since = None
        self._sweep_occlusion_reported = False
        self._sweep_holding_since = None
        self._sweep_tower_returning = False
        # 用户指定路线没有补环，也不能被自动规划结果替换（后台重建在边界处同样跳过）。
        self._custom_route = getattr(self.sweep, 'patrol_route', None)
        single_plan = getattr(self.sweep, 'single_plan', None)
        if single_plan is not None:
            from src.combat.patrol.single import SinglePlatformPatrol
            self._single = SinglePlatformPatrol(single_plan, self.cfg, self._session_started)
            if getattr(single_plan, 'station_note', ''):
                log.warning('单平台站点：%s', single_plan.station_note)
            elif getattr(single_plan, 'point_source', '') == 'spawn_avoid':
                log.info('单平台站点：刷新点中点 %.1f 压在刷新点上，挪到 %.1f（离刷新点 %.0fpx，容差 ±%.0fpx）',
                         single_plan.spawn_center_x, single_plan.point.x, single_plan.spawn_clearance_px,
                         single_plan.tolerance_px)
            # 定点开时沿用原定点模式的各项处理（脱困回定点、走不动先打怪、跟踪上下文）
            self._anchor = self._single if self._single.anchor_on else None
            self.sweep.precise_arrival = True
            if single_plan.flower:
                from src.combat.flower import FlowerSchedule
                self._flower = FlowerSchedule(single_plan.flower, self._session_started)
        # 选路避开有怪的平台只用于定点巡逻（掉台回定点）；单平台、多平台、全图巡逻本来就要去有怪的地方打
        navigator = getattr(self.core, 'navigator', None)
        if navigator is not None:
            navigator.avoid_mobs = self._anchor is not None
        if self.cfg['sweep'].get('tower_trigger', 'laps') == 'adaptive' and not self._custom_route:
            self._enable_sweep_adaptive(bool(self.costs and not self.costs.cache_loaded))
        if not initial.get('stale', True) and not initial.get('error') and can_attack(initial):
            self.sweep.start(initial['pose'])
        self._patrol_reset(initial.get('pose', {}))
        self._sweep_kind = None
        self._sweep_hold_until = self._sweep_no_stop_until = None
        self._sweep_failures = 0
        self._sweep_counts = {'walking_casts': 0, 'stationary_casts': 0, 'stop_casts': 0}
        self._sweep_still = self._sweep_jump_at = None
        self._sweep_ungrounded_since = None

    def _reset_session_state(self, directory, cancel_event):
        """通用会话状态清零并进入运行；新会话代号使旧的启动请求失效。"""
        self._session_ended = None
        self._perception_diagnostic = {}
        self._kills = set()
        self._last_signature = None
        self._motion_goal = self._motion_best = self._motion_pose_t = None
        self.last_motion_progress = None
        self.events.clear()
        self.stop_reason, self.state, self.running = '', 'running', True
        self._auto_resume_cancel_event=cancel_event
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

    def _record_session_start(self):
        self._record({'timestamp': self._session_started, 'kind': 'session_start', 'strategy': self.strategy})
        self._record({'timestamp': self._session_started, 'kind': 'sweep_route_selected',
                      **self.sweep.status()})
        for group in self.sweep.status().get('unreachable_groups', []):
            self._record({'timestamp': self._session_started, 'kind': 'sweep_unreachable_group', **group})
        # 启动后才建的常驻对象（换图后的模板、路线规划、测谎模型）在开始巡逻时补冻一次
        from src.common.gc_tuning import refreeze
        refreeze('开始巡逻')

    def stop_session(self, reason='user_stop', emergency=False):
        with self._lock:
            self.caster.release('session_stop')
            self._cancelled_through = max(self._cancelled_through, self._latest_start_request)
            self._start_generation += 1
            was_running = self.running
            if was_running:
                self._session_ended = time.perf_counter()
                if self.sweep_hazards:
                    try:
                        self.sweep_hazards.save()
                    except OSError:
                        log.exception('扫荡地图风险保存失败')
                if self.costs:
                    try:
                        self.costs.save()
                    except OSError:
                        log.exception('M5成本保存失败')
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
                self.core.driver.release_all()
            if was_running:
                for episode in self._return_meter.finish(time.perf_counter(), reason):
                    self._record(episode)
                self._record({'timestamp': time.perf_counter(), 'kind': 'session_stop', 'reason': reason})
            self._release_control()
            return self.status()

    def pause(self, reason):
        """暂停运行中的会话：取消当前动作、松开按键，会话与路线进度保留。返回是否暂停。"""
        with self._lock:
            if not self.running or self.paused:
                return False
            self.paused, self._paused_at = reason, time.perf_counter()
            self.caster.release('pause')
            self.state = 'paused'
            self._cancel_action(reason)
            self.core.driver.release_all()
            self.recovery.freeze(self._paused_at)
            self._record({'timestamp': self._paused_at, 'kind': 'session_pause', 'reason': reason})
            return True

    def resume(self, now=None):
        """从暂停继续同一会话；感知/进度计时从现在重新起算，暂停时长不算作超时。"""
        with self._lock:
            if not self.running or not self.paused:
                return False
            now = time.perf_counter() if now is None else now
            self._record({'timestamp': now, 'kind': 'session_resume', 'reason': self.paused,
                          'paused_s': round(now-self._paused_at, 3)})
            self.paused = self._paused_at = None
            self.state = 'running'
            self._progress = now
            # 出手延迟从恢复时刻算起：暂停期间怪进框不算反应慢（11-01 实测失焦暂停被记成 6.3s）
            self._cast_allowed_since = now
            self._patrol_off_since = None
            self.recovery.thaw(now)
            return True

    def _check_gate(self, now):
        """急停/关闭允许控制立即停止；仅游戏失焦则暂停会话，focus_resume_s 内回到游戏即原路线继续。"""
        core = self.core
        if core.executor.cancel.is_set() or not getattr(core, 'allowed', True):
            self.stop_session('external_stop_or_focus_lost'); return
        if getattr(core, 'user_paused', False) is True:
            # 用户按暂停键：不限时长。已在失焦暂停就改记为用户暂停（不再走失焦超时）；
            # 测谎暂停期间不动，测谎恢复会话后下一拍再暂停。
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
                if self.cfg['combat'].get('focus_auto_return', False):
                    try:
                        core.focus_game_window()
                        if core._gate():
                            self.resume(now)
                            return
                    except Exception:
                        log.exception('失焦后自动切回游戏失败')
                self.stop_session('external_stop_or_focus_lost')
        elif self.paused == 'focus_lost':
            self.resume(now)

    def tracking_context(self) -> TrackingContext:
        """本帧跟踪上下文（06B §9.2）。

        ``VisionLoop`` 在另一线程读取，必须在锁内取一致快照：模式、会话代号与定点锚点要来自
        同一时刻，不能拼出“上一会话的定点 + 这一会话的代号”。
        """
        with self._lock:
            session = self._start_generation
            if not self.running:
                return TrackingContext('idle', session)
            if self.paused:
                return TrackingContext('paused', session)
            if self.recovery.state == 'active':
                # 脱困接管期间人物识别按“人物在移动”处理，不享受定点无上限估计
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
            stats = asdict(self.fsm.stats) if self.fsm else None
            if stats:
                stats['platforms_visited'] = len(self.patrol.visited)
                end = self._session_ended if self._session_ended is not None else time.perf_counter()
                elapsed = max(0., end-self._session_started)
                stats['avg_kills_per_minute'] = stats['total_kills']*60/elapsed if elapsed > 0 else 0.
            return {'running': self.running, 'state': self.state, 'stop_reason': self.stop_reason,
                    'attack_mode': 'hold' if self.caster.hold_mode else 'tap',
                    'attack_key_held': self.caster.holding,
                    'paused': self.paused,
                    'focus_remaining_s': (max(0., float(self.cfg['combat'].get('focus_resume_s', 30.))
                                              - (time.perf_counter()-self._paused_at))
                                          if self.paused == 'focus_lost' and self._paused_at is not None else None),
                    'focus_auto_return': bool(self.cfg['combat'].get('focus_auto_return', False)),
                    'combat_state': self.fsm.state.value if self.fsm else 'idle',
                    'patrol_state': self.patrol.state.value if self.patrol else 'combat',
                    'current_target': asdict(self.fsm.target) if self.fsm and self.fsm.target else None,
                    'current_platform': self.patrol.current.platform_id if self.patrol and self.patrol.current else None,
                    'stats': stats,
                    'action_running': bool(self.worker and self.worker.is_alive()),
                    'route': [asdict(p) for p in self.patrol.route] if self.patrol else [],
                    'visited': sorted(self.patrol.visited) if self.patrol else [],
                    'skipped': sorted(self.patrol.skipped) if self.patrol else [],
                    'route_index': self.patrol.index if self.patrol else None,
                    'visited_points': sorted(self.patrol.visited_points) if self.patrol else [],
                    'skipped_points': sorted(self.patrol.skipped_points) if self.patrol else [],
                    'covered_spawn_count': self.patrol.covered_spawn_count if self.patrol else 0,
                    'planned_spawn_count': sum(len(p.spawn_xs) for p in self.patrol.route) if self.patrol else 0,
                    'planned_spawn_points': sum(bool(p.spawn_xs) for p in self.patrol.route) if self.patrol else 0,
                    'visited_spawn_points': sum(bool(self.patrol.route[i].spawn_xs) for i in self.patrol.visited_points) if self.patrol else 0,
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
