"""5Hz 决策与异步 M3 动作；会话独占桥接控制锁，停止后必须等动作退出。"""
from src.common.skills import selected_skill, cast_interval_s
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
import json
import logging
import math
import threading
import time

from src.bridge.actions import ExecutorBusy
from src.motion.controller import MotionAborted
from src.input.input_driver import InputBlocked
from src.combat.cast import CastController
from src.combat.approach import cast_reposition_x, rope_safe_positions
from src.combat.models import CombatAction
from src.combat.action_result import action_cancelled
from src.combat.fsm import CombatFSM, CombatState
from src.combat.grounding import GroundMonitor
from src.combat.patrol import build_route, choose_entry_index, PlatformPatrolFSM, PatrolState, PatrolPoint, patrol_mode
from src.combat.sites import load_spawns, build_sites
from src.combat.memory import MobMemory
from src.combat.view import view_rect, visible_fraction
from src.combat.costs import CostModel
from src.combat.scheduler import SiteScheduler
from src.combat.triangle import build_triangle_route, build_service_sites, ThreeAnchorScheduler
from src.combat.travel import Travel
from src.combat.sweep import build_sweep_route
from src.combat.sweep_adaptive import SweepAdaptive, attributed_death
from src.combat.scanning import PlatformScanner
from src.combat.targeting import live_mobs, finite_position, can_attack, mob_platform, coverage_at
from src.player.contract import TrackingContext
from src.recovery.contract import Clue, RecoveryInputs
from src.recovery.supervisor import RecoverySupervisor

log = logging.getLogger(__name__)


def combat_view(perception, fsm, graph, cfg, platform_id=None, site=None):
    """目标过滤共用入口；旧模式保留平台规则，动态模式限定工作窗口。"""
    from src.combat.sites import leash_filter
    mobs = perception.get('mobs', [])
    if site is not None:
        selected = leash_filter(mobs, site, graph, cfg)
    else:
        selected = [m for m in mobs if m.get('in_range') or
                    mob_platform(m, graph, cfg['combat']['platform_tolerance_px']) == platform_id]
    if fsm.range_recovery and fsm.target:
        selected_ids = {id(m) for m in selected}
        selected = [m for m in mobs if id(m) in selected_ids or m.get('track_id') == fsm.target.track_id]
    return dict(perception, mobs=selected)


class MotionCancellation:
    """外部急停与单动作中断分开，攻击抢占永不清除外部急停。"""
    def __init__(self, external, internal):
        self.external, self.internal = external, internal

    def is_set(self):
        return self.external.is_set() or self.internal.is_set()


class CombatLoop(threading.Thread):
    def __init__(self, core, map_doc, hp_reader=None):
        super().__init__(name='CombatLoop', daemon=True)
        self.core, self.cfg, self.map_doc = core, core.cfg, map_doc
        fps = float(self.cfg['combat']['fps'])
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('combat.fps 必须为有限正数')
        self.period = 1/fps
        self._halt = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.RLock()
        self._action_cancel = threading.Event()
        self._motion_cancel = MotionCancellation(core.executor.cancel, self._action_cancel)
        self._get_pose = None
        if core.motion is not None:
            self.attach_motion(core.motion)
        self.ground = GroundMonitor(self.cfg)
        if hasattr(core.driver, 'add_listener'):
            core.driver.add_listener(self.ground.on_key)
        self.caster = CastController(core.driver, self.cfg, wait=self._action_cancel.wait,
                                     ground_guard=self._grounded if self._get_pose else None,
                                     on_cast=lambda: self._wake.set())
        # hp_reader is retained only for compatibility with older callers; never invoked.
        self.fsm = self.patrol = None
        self.mode = patrol_mode(self.cfg)
        self.strategy = 'dynamic'
        self._scheduler_selection_serial = None
        self.sites = []
        self.memory = self.scheduler = self.costs = self.travel = None
        self._site_id = None
        self.site_state, self.sched_reason = 'camp', 'camp'
        self._site_started = None
        self._driveby = False
        self.sweep = None
        self._start_generation = 0
        self._latest_start_request = -1
        self._cancelled_through = -1
        self._auto_resume_cancel_event = None
        self._sweep_adaptive = self._sweep_learning = None
        self._sweep_rebuild = self._sweep_rebuilt = None
        self._sweep_attributed_kills = 0
        self._sweep_start_pose = {}
        self.sweep_hazards = None
        self._sweep_occluded_since = None
        self._sweep_occlusion_reported = False
        self._sweep_holding_since = None
        self._edge_guard = None
        self._patrol_last_on = None
        self._edge_falls = {}
        self._sweep_tower_returning = False
        self._sweep_kind = None
        self._sweep_hold_until = self._sweep_no_stop_until = None
        self._sweep_failures = 0
        self._sweep_counts = {'walking_casts': 0, 'stationary_casts': 0, 'stop_casts': 0}
        self._sweep_still = self._sweep_jump_at = None
        self._sweep_ungrounded_since = None
        self._action_chain = False
        self.routes_dir = None
        self._custom_route = None
        self._anchor = None               # 单平台定点状态机（M8）；其他模式为None
        self.route_source = None
        self._patrol_leg = self._patrol_off_since = None
        self._patrol_off_count, self._patrol_last_off = 0, None
        self._patrol_off_platform = None
        self._perception_diagnostic = {}
        # 统一脱困：所有 A/B 类异常只提交线索，由它决定接管、核实与是否停止（06B §9.1）。
        self.recovery = RecoverySupervisor(self.cfg, plan_exists=self._recovery_plan_exists,
                                           nearest_route_point=self._recovery_route_point)
        self._recovery_taken = False
        self._tick_grounded = self._ground_pose = self._tick_thread = None
        from src.combat.sweep_motion import CoastModel
        # 滑行模型跨会话保留：初值由客户端地面阻力与延迟推导，停稳复核只在线修正延迟部分的偏差。
        self._sweep_coast = CoastModel(self._initial_coast_px())
        self._status_now = None
        self.running = False
        self.paused = None                # 暂停原因：会话保留、不派发动作、不按键
        self._paused_at = None
        self.state, self.stop_reason = 'stopped', ''
        self.worker = None
        self._result = self._owner = None
        self._owns_control = False
        self._cancel_reason = ''
        self.events = deque(maxlen=int(self.cfg['combat']['event_buffer']))
        self._log_path = None
        self.last_tick_ms = self.max_tick_ms = 0.
        self.last_tick_phases_ms = {}
        self.max_tick_phases_ms = {}
        self._tick_profile = None
        self.last_tick_profile = {}
        self.max_tick_profile = {}
        self._motion_goal = self._motion_best = self._motion_pose_t = None
        self.last_motion_progress = None
        # 移动无进展起点：同一目标失败后立刻重试时继承，不随重新派发清零；攻击按住不算移动进展。
        self._move_progress = 0.
        self._stall_carry = None          # (goal, move_progress, failed_at)
        self._sweep_attack_at = None      # 最近一次按住/按下攻击键的时刻，解卡判定用
        self._heartbeat_at = None

    def _initial_coast_px(self):
        """flow_coast_px>0 为显式覆盖；0 时 = 走速×(定位滞后+输入延迟) + 客户端 walkDrag 滑行距离。"""
        explicit = float(self.cfg['sweep'].get('flow_coast_px') or 0.)
        if explicit > 0:
            return explicit
        from src.topology.builder import Physics
        motion = self.cfg['motion']
        latency = (float(motion['release_lead_ms'])+float(motion.get('input_latency_ms', 0.)))/1000
        return Physics.from_cfg(self.cfg['physics'], self.map_doc).release_overshoot(latency)

    def _grounded(self):
        with self._measure_tick('ground_pose'):
            pose = self._get_pose()
        if threading.get_ident() == self._tick_thread:
            self._ground_pose = pose     # 决策线程本拍的定位，导航视图复用；施法线程的读取不混进来
        with self._measure_tick('ground_update'):
            return self.ground.update(pose, time.perf_counter())

    @contextmanager
    def _measure_tick(self, name):
        """只统计当前决策线程；施法工作线程不得混入同一份CPU/墙钟计时。"""
        profile = self._tick_profile
        if profile is None or profile['thread_id'] != threading.get_ident():
            yield
            return
        key = profile['phase']+'.'+name
        started, cpu_started = time.perf_counter(), time.thread_time()
        try:
            yield
        finally:
            wall, cpu = time.perf_counter()-started, time.thread_time()-cpu_started
            values = profile['sections'].setdefault(key, [0., 0., 0])
            values[0] += wall*1000
            values[1] += cpu*1000
            values[2] += 1

    def _motion_wait(self, duration):
        deadline = time.perf_counter()+duration
        while True:
            if self._motion_cancel.is_set():
                raise MotionAborted('急停')
            remaining = deadline-time.perf_counter()
            if remaining <= 0:
                return
            self._action_cancel.wait(min(remaining, 1/self.cfg['motion']['loop_hz']))

    def _record(self, event):
        if self.strategy == 'sweep' and self.sweep_hazards and event.get('kind') in (
                'sweep_unstick_jump', 'sweep_perception_failure'):
            pose = self._get_pose() if self._get_pose else None
            self.sweep_hazards.record(event.get('platform_id', getattr(pose, 'platform_id', None)),
                event.get('x', getattr(pose, 'x', None)), event['kind'], event['timestamp'])
        self.events.append(event)
        with self._measure_tick('event_emit'):
            self.core.emit({'type': 'combat', **event})
        if self._log_path:
            try:
                if self._log_path.exists() and self._log_path.stat().st_size >= 64 * 2**20:
                    base = getattr(self, '_log_base', self._log_path)
                    self._log_base = base
                    self._log_part = getattr(self, '_log_part', 0) + 1
                    self._log_path = base.with_name(f'{base.stem}-part{self._log_part:06d}{base.suffix}')
                with self._measure_tick('event_log_open'):
                    stream = self._log_path.open('a', encoding='utf-8')
                try:
                    with self._measure_tick('event_json'):
                        payload = json.dumps(event, ensure_ascii=False)+'\n'
                    with self._measure_tick('event_log_write'):
                        stream.write(payload)
                finally:
                    # 文本缓冲可能直到close才真正写盘，必须与write分开测量。
                    with self._measure_tick('event_log_close'):
                        stream.close()
            except OSError:
                log.exception('战斗事件写入失败')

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

    def attach_motion(self, motion):
        """启动时地图不可用、识别到地图后才创建 M3 运动控制器时补接。"""
        motion.cancel = self._motion_cancel
        if hasattr(motion, 'sleep'):
            # M3 已有可注入的等待接口；保持等待时长，增加取消检查。
            # 避免长 settle/rope 等待拖延 M5 攻击抢占，不修改 M3 实现。
            motion.sleep = self._motion_wait
        self._get_pose = getattr(motion, 'get_pose', None)
        caster = getattr(self, 'caster', None)
        if caster is not None and caster.ground_guard is None and self._get_pose:
            caster.ground_guard = self._grounded

    def start_session(self, approved=False, strategy=None, route=None, *, request_id=None, cancel_event=None):
        if approved is not True:
            raise ValueError('必须显式 approved=true')
        if route is not None and strategy != 'sweep':
            raise ValueError('route 只能与 strategy=sweep 一起使用')
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                return {'running':False,'stop_reason':'start_cancelled'}
            if request_id is not None:
                if type(request_id) is not int or request_id < 0:
                    raise ValueError('启动请求编号必须为非负整数')
                if request_id <= max(self._cancelled_through, self._latest_start_request):
                    return {'running': False, 'stop_reason': 'start_cancelled'}
                self._latest_start_request = request_id
            generation = self._start_generation
        route_source = route      # 下方 route 变量会被复用为巡逻点；原始来源供测谎后恢复同一路线
        prepared = None
        if strategy == 'sweep':
            with self._lock:
                if self.running:
                    if self.strategy != strategy:
                        raise ExecutorBusy('运行中的会话不能切换strategy')
                    return self.status()
            # 首次规划和磁盘缓存不持会话锁；期间tick/status/stop仍可正常响应。
            prepared = self._prepare_sweep() if route is None else self._prepare_patrol_route(route)
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                return {'running':False,'stop_reason':'start_cancelled'}
            if request_id is not None and (request_id <= self._cancelled_through
                    or request_id != self._latest_start_request
                    or generation != self._start_generation):
                return {'running': False, 'stop_reason': 'start_cancelled'}
            if generation != self._start_generation:
                raise ExecutorBusy('路线准备期间会话已停止或重新启动')
            if self.running:
                if strategy is not None and strategy != self.strategy:
                    raise ExecutorBusy('运行中的会话不能切换strategy')
                return self.status()
            if strategy not in (None, 'dynamic', 'three_anchor', 'sweep'):
                raise ValueError('未知combat strategy')
            if strategy == 'three_anchor' and patrol_mode(self.cfg) != 'dynamic':
                raise ValueError('three_anchor strategy需要dynamic执行模式')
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
            try:
                directory = self.core.runtime/'combat'
                directory.mkdir(parents=True, exist_ok=True)
                self.mode = patrol_mode(self.cfg)
                self.strategy = strategy or 'dynamic'
                self.route_source = route_source
                if self.strategy != 'sweep':
                    self.caster.skill_name = self.cfg['combat'].get('skill', 'thunderbolt')
                    self.caster.interval_s = cast_interval_s(self.cfg)
                route_cfg = dict(self.cfg, patrol=dict(self.cfg['patrol'], full_spawn_route=self.mode == 'full_spawn'))
                self.sweep = None
                self._custom_route = None
                self._anchor = None
                if self.strategy == 'sweep':
                    # 扫荡策略独立于patrol.mode；不加载动态工作点/清债调度。
                    graph = self.core.motion.graph
                    self.spawns, self.sweep, prepared_costs = prepared
                    route = [PatrolPoint(p.platform_id, p.x, 0) for p in self.sweep.points]
                elif self.mode == 'dynamic':
                    graph = self.core.motion.graph
                    self.spawns = load_spawns(self.map_doc, graph, self.cfg)
                    self.sites = build_sites(self.spawns, graph, self.cfg, directory/'sites.json')
                    route = [PatrolPoint(s.platform_id, s.anchor_x, len(s.hittable)) for s in self.sites]
                else:
                    route = build_route(self.map_doc, self.core.motion.graph, route_cfg,
                                        directory/self.cfg['patrol']['route_cache'])
                if not route:
                    raise RuntimeError('地图没有可用怪物巡逻点')
                self.fsm = CombatFSM(self.core.motion.graph, self.cfg)
                entry = 0
                initial = self.core.perception_status()
                if (self.mode == 'full_spawn' and not initial.get('stale',True)
                        and not initial.get('error') and can_attack(initial)):
                    # 从当前定位最近可达出生区接入预生成的环；随后完全按静态顺序走。
                    entry = choose_entry_index(route,self.core.motion.graph,self.cfg,initial['pose'])
                self.patrol = PlatformPatrolFSM(route, route_cfg, self.core.motion.graph, start_index=entry)
                self.scanner = PlatformScanner(self.map_doc, self.core.motion.graph, self.cfg)
                self.fsm.last_cast_time = self.caster.last_cast_time
                if self.caster.last_cast_time is not None and not self.caster.ready():
                    self.fsm.state = CombatState.COOLDOWN
                self.fsm.stats.session_start = time.time()
                self._session_started = self._progress = time.perf_counter()
                self._status_now = self._session_started
                if self.strategy == 'sweep':
                    # B11按本次会话计量，旧会话的启动峰值不能污染新一轮实测。
                    self.last_tick_ms = self.max_tick_ms = 0.
                    self.max_tick_phases_ms = {}
                    self.last_tick_profile = {}
                    self.max_tick_profile = {}
                    self.memory = self.scheduler = self.costs = self.travel = None
                    self.costs = prepared_costs
                    self._sweep_learning = None
                    if self.costs:
                        from src.combat.sweep_learning import SweepLearning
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
                    anchor_plan = getattr(self.sweep, 'anchor_plan', None)
                    if anchor_plan is not None:
                        from src.combat.anchor_patrol import AnchorPatrol
                        self._anchor = AnchorPatrol(anchor_plan, self.cfg, self._session_started)
                        self.sweep.precise_arrival = True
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
                elif self.mode == 'dynamic':
                    self.costs = CostModel(self.core.motion.graph, self.cfg, directory/self.cfg['costs']['file'])
                    self.scheduler = SiteScheduler(self.sites, self.cfg)
                    if self.strategy == 'three_anchor':
                        triangle = build_triangle_route(self.spawns, self.sites, self.core.motion.graph,
                                                        self.cfg, self.costs)
                        self.sites = build_service_sites(self.spawns, self.sites, self.core.motion.graph, self.cfg)
                        route = [PatrolPoint(s.platform_id, s.anchor_x, len(s.hittable)) for s in self.sites]
                        self.patrol = PlatformPatrolFSM(route, route_cfg, self.core.motion.graph)
                        self.scheduler = ThreeAnchorScheduler(self.sites, self.cfg, triangle)
                        # 固定主环规划在会话计时外完成，不混入供给/击杀率或感知超时。
                        self._session_started = self._progress = time.perf_counter()
                        self._status_now = self._session_started
                        self.fsm.stats.session_start = time.time()
                    self.memory = MobMemory(self.spawns, self.sites, self.core.motion.graph, self.cfg, self._session_started)
                    self.travel = Travel(self.core.motion.graph, self.costs, self.cfg,
                        navigation_timeout_s=(self.cfg['combat']['stuck_timeout_s']
                                              if self.strategy == 'three_anchor' else None))
                    self._site_id = self._site_started = None
                    self._scheduler_selection_serial = None
                    self.site_state, self.sched_reason = 'camp', 'camp'
                    self._driveby = False
                    self._clear_reported = set()
                    self._leg_prediction = None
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
                self._log_base, self._log_part = self._log_path, 0
                self.recovery.reset('session_start')
                self._record({'timestamp': self._session_started, 'kind': 'session_start', 'strategy': self.strategy})
                if self.strategy == 'sweep':
                    self._record({'timestamp': self._session_started, 'kind': 'sweep_route_selected',
                                  **self.sweep.status()})
                    for group in self.sweep.status().get('unreachable_groups', []):
                        self._record({'timestamp': self._session_started, 'kind': 'sweep_unreachable_group', **group})
                if self.strategy == 'three_anchor':
                    self._record({'timestamp': self._session_started, 'kind': 'triangle_route_selected',
                                  **self.scheduler.status()})
                return self.status()
            except Exception:
                self._release_control()
                raise

    def _release_control(self):
        if self._owns_control and not (self.worker and self.worker.is_alive()):
            self._action_cancel.clear()
            self._owns_control = False
            self.core.executor._busy.release()

    def stop_session(self, reason='user_stop', emergency=False):
        with self._lock:
            self.caster.release()
            self._cancelled_through = max(self._cancelled_through, self._latest_start_request)
            self._start_generation += 1
            was_running = self.running
            if was_running:
                self._session_ended = time.perf_counter()
                if self.strategy == 'sweep' and self.sweep_hazards:
                    try:
                        self.sweep_hazards.save()
                    except OSError:
                        log.exception('扫荡地图风险保存失败')
                if self.mode == 'dynamic' and self.travel:
                    self.travel.stop(self._session_ended)
                if self.costs:
                    try:
                        self.costs.save()
                    except OSError:
                        log.exception('M5成本保存失败')
            self.running, self.stop_reason = False, reason
            self.paused = self._paused_at = None
            self.state = 'emergency' if emergency else 'stopped'
            self.recovery.reset(reason)
            if self._owns_control:
                self._action_cancel.set()
                self.core.executor.cancel.set()
                self.core.driver.release_all()
            if was_running:
                self._record({'timestamp': time.perf_counter(), 'kind': 'session_stop', 'reason': reason})
            self._release_control()
            return self.status()

    def pause(self, reason):
        """暂停运行中的会话：取消当前动作、松开按键，会话与路线进度保留。返回是否暂停。"""
        with self._lock:
            if not self.running or self.paused:
                return False
            self.paused, self._paused_at = reason, time.perf_counter()
            self.caster.release()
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
            if self._anchor:
                self._anchor.shift(now-self._paused_at)   # 暂停期间定时巡逻计时冻结
            self.paused = self._paused_at = None
            self.state = 'running'
            self._progress = now
            self._patrol_off_since = None
            self.recovery.thaw(now)
            return True

    def _check_gate(self, now):
        """急停/关闭允许控制立即停止；仅游戏失焦则暂停会话，focus_resume_s 内回到游戏即原路线继续。"""
        core = self.core
        if core.executor.cancel.is_set() or not getattr(core, 'allowed', True):
            self.stop_session('external_stop_or_focus_lost'); return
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

    def _frame_fresh(self, perception, now) -> bool:
        """快照本身是否新鲜：只看帧时间戳与 stale/error（06B §3.2、§4）。

        定位是否可用**不**在这里：那由 ``nav_pose`` 表达。把两者混在一起会让“小地图定位丢失”
        在 5 秒时被当成 ``frame_stale``，而它应该是 8 秒时的 ``pose_lost``。
        """
        timestamp = perception.get('timestamp')
        return bool(isinstance(timestamp, (int, float)) and math.isfinite(timestamp)
                    and now-timestamp <= self.cfg['perception']['stale_s']
                    and not perception.get('stale', True) and not perception.get('error'))

    def _recovery_inputs(self, perception, frame_fresh: bool, navigation, now) -> RecoveryInputs:
        """把本拍的调度状态整理成脱困模块的输入；人物识别结果只写诊断，不参与判断。"""
        pose = perception.get('pose') or {}
        anchor = None
        if self._anchor is not None:
            point = self._anchor.plan.point
            anchor = (point.platform_id, float(self._anchor.anchor_x),
                      float(self._anchor.plan.tolerance_px))
        moving = bool(self.worker is not None and self._owner != 'unstuck'
                      and self._action_kind in ('walk', 'navigate'))
        if not moving and self.strategy != 'sweep' and self.fsm is not None:
            moving = self.fsm.state == CombatState.APPROACH
        climbing = bool(self.worker is not None and self._action_kind == 'navigate') \
            or bool({'up', 'down'} & self.core.driver.active)
        nav = (navigation or {}).get('pose') or {}
        platform, x = nav.get('platform'), nav.get('x')
        on_route = None
        if self._custom_route and isinstance(platform, int) and x is not None:
            on_route = self._patrol_on_route(platform, x)
        progress_ts = max(self._progress, self._action_started) if self.worker else self._progress
        if moving and self.worker is not None and self._move_progress > 0:
            progress_ts = self._move_progress
        goal = ((self._action_platform, float(self._action_x))
                if self.worker is not None and isinstance(self._action_platform, int)
                and isinstance(self._action_x, (int, float)) else None)
        return RecoveryInputs(
            now=now, mode='stationary' if self._anchor is not None else 'patrol',
            frame_fresh=bool(frame_fresh), nav_pose=(navigation or {}).get('pose'),
            moving_action=moving, progress_ts=float(progress_ts),
            climbing_expected=climbing, anchor=anchor, on_route=on_route,
            self_brief=perception.get('self') if isinstance(perception.get('self'), dict) else None,
            facing=getattr(self.core.driver, 'facing', None), goal=goal)

    def _recovery_plan_exists(self, pid, x, target) -> bool:
        """脱困核验用：从当前位置到目标是否有路径（拓扑由本循环持有）。"""
        motion = getattr(self.core, 'motion', None)
        if motion is None or not isinstance(pid, int):
            return False
        from src.topology.planner import find_path
        return find_path(motion.graph, pid, float(x), int(target[0]), motion.walk_speed) is not None

    def _recovery_route_point(self, pose):
        """最近（规划耗时最短）的路线点：扫荡/指定路线用路线点，静态巡逻用巡逻点。"""
        motion = getattr(self.core, 'motion', None)
        if motion is None or not pose or not isinstance(pose.get('platform'), int):
            return None
        if self.strategy == 'sweep' and self.sweep is not None:
            points = [(p.platform_id, float(p.x)) for p in list(self.sweep.main)+list(self.sweep.tower)]
        elif self.patrol is not None and self.patrol.route:
            points = [(p.platform_id, float(p.x)) for p in self.patrol.route]
        else:
            return None
        from src.topology.planner import find_path
        best = None
        for pid, x in points:
            plan = find_path(motion.graph, pose['platform'], float(pose['x']), pid, motion.walk_speed, goal_x=x)
            if plan is not None and (best is None or plan.total_time < best[0]):
                best = (plan.total_time, (pid, x))
        return None if best is None else best[1]

    def _recovery_tick(self, now) -> None:
        """脱困接管期间的一拍：首拍接管原任务，之后只执行脱困指令（06B §6.2、§9.3）。"""
        if not self._recovery_taken:
            self._recovery_taken = True
            self._cancel_action('recovery_takeover')
            self.caster.release()
            self.core.driver.release_all()
        if self.worker is not None:
            if self._owner == 'unstuck' and now-self._action_started >= self._action_timeout:
                self._cancel_action('action_timeout')
            return
        command = self.recovery.next_command(now)
        if command is None:
            return      # 第 0 级等待或核验等待：本拍不提交任何动作
        if command.kind in ('navigate', 'walk'):
            self._submit(CombatAction(command.kind, command.platform_id, command.x,
                                      timeout_s=command.timeout_s), 'unstuck', now)
        else:
            self._submit(CombatAction('unstuck', command.platform_id, command.x,
                                      timeout_s=command.timeout_s, params=(command,)),
                         'unstuck', now)

    def _on_recovered(self, kind, now) -> None:
        """脱困成功收尾：补上原回归完成时该做的收尾（06B §9.6）。"""
        if kind != 'off_route':
            return
        self._record({'timestamp': now, 'kind': 'patrol_return_complete'})
        if self._anchor is not None:
            self._anchor.finish_return(now)
            while self._anchor.events:
                self._record(self._anchor.events.pop(0))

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
                    'events': list(self.events)[-20:], 'mode': self.mode, 'strategy': self.strategy,
                    'recovery': self.recovery.status().brief(),
                    **(self._dynamic_status() if self.mode == 'dynamic' and self.memory and self.strategy != 'sweep' else {}),
                    **({'sweep': dict(self.sweep.status(), **self._sweep_counts,
                                      **self._sweep_extra_status(),
                                      holding=self._sweep_hold_until is not None,
                                      **({'patrol_route': self._patrol_route_status()}
                                         if self._custom_route else {}),
                                      flow_coast_px=round(self._sweep_coast.value, 2),
                                      flow_coast_samples=self._sweep_coast.samples)}
                       if self.strategy == 'sweep' and self.sweep else {})}

    def _cancel_action(self, reason):
        if self.worker and self.worker.is_alive():
            self._cancel_reason = reason
            self._action_cancel.set()

    def _submit(self, action, owner, now):
        if self.worker is not None:
            raise RuntimeError('动作线程尚未回收')
        if action.kind not in ('cast', 'walk'):
            self.caster.release()
        self._owner, self._result, self._cancel_reason = owner, None, ''
        self._action_kind = action.kind
        self._action_edge_id = action.edge_id
        # 下降链可施法的地面：各边源平台，及需继续前行的末台；空中仍按导航门控不施法。
        graph = getattr(getattr(self.core, 'motion', None), 'graph', None)
        by_id = {e.id: e for e in graph.edges} if graph is not None and action.edge_ids else {}
        self._action_ground = {by_id[i].source for i in action.edge_ids if i in by_id}
        # 下降链逐级落地时落地确认反复重置；链进行中不为施法停步，站稳时照常边走边打。
        self._action_chain = bool(action.edge_ids)
        if action.edge_ids and action.then_x is not None:
            self._action_ground.add(action.platform_id)
        self._action_platform = action.platform_id
        self._action_x = action.x
        self._action_started, self._action_timeout = now, action.timeout_s
        carry, goal = self._stall_carry, (owner, action.platform_id, action.x)
        retry_s = float(self.cfg['recovery'].get('retry_carry_s', 3.0))
        retry = bool(carry and carry[0] == goal and 0 <= now-carry[2] <= retry_s)
        self._move_progress = carry[1] if retry else now
        if not retry:
            # 成功后的再次回点是独立动作，不能沿用上次已接近零的最佳距离。
            self._motion_goal = self._motion_best = self._motion_pose_t = None
        self._stall_carry = None
        if owner == 'sweep':
            self._sweep_start_pose = dict(self.core.perception_status().get('pose', {}))
        self._action_cancel.clear()
        stages = {'dispatch':time.perf_counter(), 'transition':
                  getattr(self.patrol,'last_transition',None) if owner=='patrol' else now}
        flow_options = {}
        if owner == 'sweep' and self.sweep is not None:
            # 派发时固定参数；预走后接M3动作本来要停稳，借此校准滑行距离。
            flow_options = dict(coast=self._sweep_coast, settle=self._sweep_kind == 'prewalk',
                                match_px=self.sweep._match_px())

        # 回调仅在本次恢复动作的线程作用域内生效，覆盖导航中间平台及抓绳内部重试。
        from src.combat.recovery_clear import RecoveryClear
        from src.motion.preflight import ground_preflight
        clear = (RecoveryClear(self.core, self._motion_wait, self._motion_cancel.is_set)
                 if owner == 'unstuck' else None)
        if clear is not None:
            clear.caster.last_cast_time = self.caster.last_cast_time

        def execute_action():
            result = {'ok': False, 'reason': 'cancelled'}
            started = time.perf_counter()
            stages['worker_start'] = started
            motion_steps = []
            try:
                if not self._motion_cancel.is_set() and self.core._gate():
                    if clear is not None and action.kind != 'navigate':
                        pose = self.core.motion.get_pose()
                        clear(getattr(pose, 'platform_id', None))
                    if action.kind == 'cast':
                        result = self.caster.cast(self.core.perception_status())
                    elif action.kind == 'unstuck':
                        # 脱困动作在动作线程内执行；成败最终由 supervisor 核验（06B §9.7）
                        from src.recovery.executor import run as run_unstuck
                        result = run_unstuck(self.core, action.params[0], self._motion_wait)
                    else:
                        ok, reason = True, ''
                        if action.kind == 'navigate':
                            stages['navigate_start'] = time.perf_counter()
                            try:
                                if owner == 'sweep' and action.edge_ids:
                                    from src.combat.sweep_motion import execute_descent_chain
                                    graph = self.core.motion.graph
                                    by_id = {e.id: e for e in graph.edges}
                                    chain = [by_id.get(i) for i in action.edge_ids]
                                    if any(e is None for e in chain) or chain[-1].target != action.platform_id:
                                        raise ValueError('下降链已失效')
                                    sweep_cfg = self.cfg['sweep']
                                    joint_px = (float(sweep_cfg.get('surface_match_px', 0.))
                                                if sweep_cfg.get('continuous_joints', False) else 0.)
                                    nav, motion_steps = execute_descent_chain(
                                        self.core.motion, chain, joint_px=joint_px, then_x=action.then_x,
                                        coast=flow_options.get('coast'))
                                elif owner == 'sweep' and action.edge_id is not None:
                                    from src.combat.sweep_motion import execute_descent
                                    edge = next((e for e in self.core.motion.graph.edges
                                                 if e.id == action.edge_id), None)
                                    if edge is None or edge.target != action.platform_id:
                                        raise ValueError('下降边已失效')
                                    sweep_cfg = self.cfg['sweep']
                                    joint_px = (float(sweep_cfg.get('surface_match_px', 0.))
                                                if sweep_cfg.get('flow_route', False)
                                                and sweep_cfg.get('continuous_joints', False) else 0.)
                                    step = execute_descent(self.core.motion, edge, joint_px=joint_px)
                                    motion_steps = [dict(edge=edge.id, action=edge.action,
                                        dir=edge.direction, **{'from': edge.source, 'to': edge.target},
                                        ok=step.ok, landed=step.landed, reason=step.reason, elapsed=step.elapsed)]
                                    nav = step
                                else:
                                    nav = self.core.navigator.navigate(action.platform_id)
                            finally:
                                stages['navigate_end'] = time.perf_counter()
                            if action.edge_id is None or owner != 'sweep':
                                motion_steps = [{k:v for k,v in step.items() if k!='samples'}
                                                for step in getattr(nav,'steps',[])]
                            ok, reason = nav.ok, nav.reason
                        remaining = action.timeout_s-(time.perf_counter()-started)
                        if ok and not self._motion_cancel.is_set() and remaining > 0:
                            # Travel中间跳仅到平台；预测落点不是必须抵达的工作坐标。
                            # 交回实际Pose重规划，终点由单独walk完成。离绳/逼近仍需走位。
                            if action.kind != 'navigate' or owner not in ('travel', 'sweep', 'unstuck'):
                                platform = self.core.motion.graph.platforms[action.platform_id]
                                stages['walk_start'] = time.perf_counter()
                                try:
                                    if (owner == 'sweep' and action.kind == 'walk'
                                            and not self._platform_patrol_no_rope() and self.cfg['sweep'].get('flow_walk', False)):
                                        # 扫荡行走不追求精确停点：连续按住、提前松键，不刹车点按、不回头。
                                        from src.combat.sweep_motion import flow_walk
                                        ok = flow_walk(self.core.motion, action.x,
                                                       bounds=(platform.x_min, platform.x_max), timeout=remaining,
                                                       **flow_options)
                                    else:
                                        tolerance = (min(self.cfg['motion']['walk_tolerance'],
                                                         self._anchor.plan.tolerance_px)
                                                     if owner == 'unstuck' and self._anchor else
                                                     self.sweep.arrival_tolerance() if owner == 'sweep' and self._platform_patrol_no_rope() else None)
                                        ok = self.core.motion.walk_to_x(action.x, bounds=(None if self._platform_patrol_no_rope() and owner == 'sweep' else (platform.x_min, platform.x_max)),
                                                                        timeout=remaining, tolerance=tolerance)
                                finally:
                                    stages['walk_end'] = time.perf_counter()
                        else:
                            ok = False
                        result = {'ok': bool(ok), 'reason': reason or ('' if ok else 'motion_failed')}
            except Exception as exc:
                if isinstance(exc, (MotionAborted, InputBlocked)) or self._action_cancel.is_set():
                    # 施法停步、改道、测谎、失焦等预期取消，不是程序错误
                    log.info('战斗动作取消: %s', exc)
                else:
                    log.exception('战斗动作失败')
                result = {'ok': False, 'reason': str(exc), 'cancelled': isinstance(exc, InputBlocked)}
            finally:
                if result.get('ok') and self.caster.holding and not self._motion_cancel.is_set():
                    # A successful walk/cast boundary must not pulse the held attack key.
                    for key in tuple(self.core.driver.active):
                        if key != self.cfg['skills'][self.caster.skill_name]['key']:
                            self.core.driver.key_up(key)
                else:
                    self.core.driver.release_all()
                stages['worker_end'] = time.perf_counter()
                if clear is not None:
                    result['recovery_clear_events'] = list(clear.events)
                    if clear.caster.last_cast_time is not None:
                        with self.caster._lock:
                            self.caster.last_cast_time = max(
                                self.caster.last_cast_time or float('-inf'), clear.caster.last_cast_time)
                if action.kind != 'cast':
                    result.update(timing=dict(stages),motion_steps=motion_steps)
                with self._lock:
                    self._result = result

        def execute():
            with ground_preflight(clear):
                execute_action()

        self.worker = threading.Thread(target=execute, name='CombatAction', daemon=True)
        self.worker.start()

    def _poll_worker(self, now):
        if not self.worker or self.worker.is_alive():
            return
        result, owner, reason = self._result, self._owner, self._cancel_reason
        self.worker = self._result = self._owner = None
        self._action_cancel.clear()
        if not self.running:
            self._release_control()
            return
        result = result or {'ok': False, 'reason': 'worker_no_result'}
        for event in result.pop('recovery_clear_events', []):
            self._record(event)
        if 'timing' in result:
            # 一次回收记录所有阶段，动作线程内不写日志，避免埋点阻塞移动。
            self._record({'timestamp':now,'kind':'action_timing','owner':owner,
                          'action':self._action_kind,'platform_id':self._action_platform,
                          'x':self._action_x,'stages':dict(result['timing'],poll=now)})
        if reason:
            result = dict(result,ok=False,reason=reason,cancelled=reason != 'action_timeout')
        if owner == 'sweep':
            # 历史E系列缺少实际起终点；后续成本回放必须保留派发时的位置。
            result = dict(result, action=self._action_kind, start_pose=dict(self._sweep_start_pose),
                          goal_pose={'platform': self._action_platform, 'x': self._action_x})
        self._record({'timestamp': now, 'kind': 'action_result', 'owner': owner, **result})
        if owner == 'combat':
            if reason in ('range_wait_ground', 'patrol_departure', 'dynamic_departure', 'lie_detector_pause'):
                # 入范围停横移/定时交还巡逻均不虚报逼近到达或失败。
                self.fsm.in_flight = None
            else:
                self.fsm.complete_action(result, now)
        elif owner == 'travel':
            stages = result.get('timing', {})
            actual = max(0., stages.get('worker_end', now)-stages.get('worker_start', self._action_started))
            self.travel.on_hop_result(dict(result, actual_s=actual,
                reason='priority_attack' if reason == 'dynamic_departure' else result.get('reason', '')), now)
            # 同tick换点会调用Travel.start清队列，先保留刚回收的成功/失败跳记录。
            self._dynamic_events()
        elif owner == 'sweep':
            if not self._sweep_result(result, now):
                return
        elif owner == 'anchor_chase':
            pass   # 小步追只是同平台走位，不计路线到达或导航失败
        elif owner == 'unstuck':
            # 脱困动作的成败只交给 supervisor 核验，不计入任何原任务的成败统计（06B §9.7）
            self.recovery.on_action_result(result, now)
        elif owner in ('scan', 'site_return'):
            # 扫描/遮挡横移不代表跨平台到达，不计巡逻失败或刷新清完计时。
            pass
        elif reason == 'priority_attack':
            self.patrol.in_flight = None
            self.patrol.last_fresh = now
            self.patrol._transition(PatrolState.COMBAT, now, reason)
        else:
            self.patrol.complete_action(result, now)
        if result.get('ok'):
            self._progress = now
        elif not action_cancelled(result) and owner != 'cast' and self._action_kind != 'cast':
            # 真实移动失败/超时：保留无进展起点，紧接着重派同一目标时继承
            self._stall_carry = ((owner, self._action_platform, self._action_x), self._move_progress, now)

        if self.mode == 'dynamic' and self._driveby and owner == 'combat':
            # 顺路施法完成或目标已离开都恢复原腿，真实冷却继续约束下一次攻击。
            self._driveby = False
            if result.get('ok') and 'cast_time' in result:
                self._record({'timestamp': now, 'kind': 'driveby_cast', 'site_id': self._site_id,
                              'cast_time': result['cast_time'], 'track_ids': result.get('track_ids', [])})
            self.travel.resume(self.core.perception_status().get('pose', {}), now)

    def _heartbeat(self, perception, navigation, now):
        """每秒一条轻量心跳：长空档、连续失败事后可还原当时状态，不必保存画面。"""
        interval = float(self.cfg['combat'].get('heartbeat_s', 1.0))
        if interval <= 0 or (self._heartbeat_at is not None and now-self._heartbeat_at < interval):
            return
        self._heartbeat_at = now
        mobs = live_mobs(perception)
        me = perception.get('self') if isinstance(perception.get('self'), dict) else {}
        nav = (navigation or {}).get('pose') or {}
        self._record({'timestamp': now, 'kind': 'heartbeat',
            'anchor': self._anchor.state if self._anchor is not None else None,
            'platform': nav.get('platform'), 'x': nav.get('x'),
            'self': {k: me.get(k) for k in ('identity', 'position', 'reason')},
            'grounded': perception.get('pose', {}).get('grounded'),
            'mobs': len(mobs), 'in_range': sum(1 for m in mobs if m.get('in_range')),
            'holding': self.caster.holding, 'keys': sorted(self.core.driver.active),
            'owner': self._owner if self.worker else None,
            'action': self._action_kind if self.worker else None,
            'move_stall_s': round(now-self._move_progress, 2) if self.worker else None,
            'recovery': getattr(self.recovery, 'state', None)})

    def _stuck_elapsed(self, now):
        # 等待刷怪/感知恢复的时间不能算作刚派发动作的无进展时间。
        since = max(self._progress, self._action_started) if self.worker else self._progress
        return max(0., now-since)

    def _note_motion_progress(self, now):
        # 只读新鲜M3位置；用朝固定动作目标的最好距离识别净进展，摆动不能续命。
        if not self.worker or self._action_kind == 'cast' or not self._get_pose:
            return
        pose = self._get_pose()
        if (pose is None or not pose.ok or not all(isinstance(v,(int,float)) and math.isfinite(v)
                for v in (pose.t,pose.x,pose.feet_y))
                or not 0 <= now-pose.t <= min(self.cfg['motion']['pose_timeout'],self.cfg['perception']['stale_s'])
                or (self._motion_pose_t is not None and pose.t <= self._motion_pose_t)):
            return
        platform = self.core.motion.graph.platforms.get(self._action_platform)
        if platform is None or self._action_x is None:
            return
        y = platform.surface_y_at(self._action_x)
        if y is None:
            return
        self._motion_pose_t = pose.t
        goal = (self._owner,self._action_platform,self._action_x)
        remaining = math.hypot(pose.x-self._action_x,pose.feet_y-y)
        if goal != self._motion_goal:
            self._motion_goal,self._motion_best = goal,remaining
        elif self._motion_best-remaining >= self.cfg['combat']['motion_progress_px']:
            self._motion_best,self._progress = remaining,now
            self._move_progress = now
            self.last_motion_progress = {'timestamp':now,'pose_timestamp':pose.t,'x':pose.x,
                'feet_y':pose.feet_y,'remaining_px':remaining,'owner':self._owner,
                'goal_platform':self._action_platform,'goal_x':self._action_x}

    def _stop_in_range_walk(self, perception, now):
        # 斜坡行走不断改变 raw_y；停止行走不必先满足“可以施法”的纵向稳定门控。
        # 仅处理 M5 同平台逼近，不打断 M3 导航、跳跃/爬绳或绳顶避让。
        if (not self.worker or self._owner not in ('combat', 'site_return') or self._action_kind != 'walk'
                or (self._owner == 'combat' and self.fsm.state != CombatState.APPROACH) or not self._get_pose
                or perception['pose'].get('grounded') is not False
                or not self.caster.ready(now) or self._action_cancel.is_set()
                or not self.fsm.allows_range_interrupt(perception)
                or {'jump', 'up', 'down'} & self.core.driver.active
                or not any(m.get('in_range') for m in live_mobs(perception))):
            return
        pose = self._get_pose()
        if (pose is None or not pose.ok or pose.rope_id is not None
                or pose.platform_id != self._action_platform
                or pose.platform_id != perception['pose'].get('platform')
                or not 0 <= now-pose.t <= self.ground.stale_s):
            return
        platform = self.core.motion.graph.platforms.get(pose.platform_id)
        if platform is None or not finite_position((pose.x, pose.feet_y)):
            return
        margin = self.cfg['motion']['edge_margin']
        if not platform.x_min+margin <= pose.x <= platform.x_max-margin:
            return
        view = dict(perception, pose=dict(perception['pose'], x=pose.x, feet_y=pose.feet_y))
        if not self._platform_patrol_no_rope() and cast_reposition_x(view, self.core.motion.graph, self.cfg) is not None:
            return
        self._record({'timestamp': now, 'kind': 'walk_range_stop', 'platform_id': pose.platform_id})
        self._cancel_action('range_wait_ground')

    def _dynamic_status(self):
        now = self._status_now
        debt = [{'spawn_id': i, 'debt_age': self.memory.debt_age(i, now),
                 'max_interval_s': max(s.max_interval, self.memory.debt_age(i, now)),
                 'clear_count': s.clear_count} for i, s in self.memory.spawn_states.items()]
        site = next((s for s in self.sites if s.id == self._site_id), None)
        site = self._execution_site(site)
        return {'site_id': self._site_id, 'site_state': self.site_state,
                'site_window': site.window if site else None, 'site_anchor_x': site.anchor_x if site else None,
                'sched_reason': self.sched_reason,
                'schedule_reason': self.sched_reason,
                'debt': {str(d['spawn_id']): d for d in debt}, 'debt_tour': list(self.scheduler.tour),
                'max_debt_age_s': max((d['max_interval_s'] for d in debt), default=0.),
                'current_max_debt_age_s': max((d['debt_age'] for d in debt), default=0.),
                'max_clear_interval_s': max((d['max_interval_s'] for d in debt), default=0.),
                'spawn_cleared_count': sum(s.clear_count > 0 for s in self.memory.spawn_states.values()),
                'covered_spawn_count': sum(s.clear_count > 0 for s in self.memory.spawn_states.values()),
                'planned_spawn_count': len(self.spawns), 'expected_top': self.scheduler.expected_top,
                'planned_spawn_points': len(self.sites), 'visited_spawn_points': len(self.patrol.visited_points),
                'leg': {'site_id': self.travel.site_id, 'hop': self.travel.hop,
                        'predicted_s': self._leg_prediction,
                        'hop_index': self.travel.hop_index, 'budget_s': self.travel.leg_budget_s,
                        'elapsed_move_s': self.travel.elapsed_move_s(now),
                        'driveby_casts': self.travel.driveby_casts, 'failure_reason': self.travel.failure_reason},
                'failure_cooldown_until': dict(self.scheduler.cooldown_until),
                **({'three_anchor': self.scheduler.status()} if self.strategy == 'three_anchor' else {})}

    def _execution_site(self, site):
        if self.strategy != 'three_anchor' or site is None:
            return site
        radius = self.cfg['three_anchor']['leash_px']
        return replace(site, window=(max(site.window[0], site.anchor_x-radius),
                                     min(site.window[1], site.anchor_x+radius)))

    def _select_site(self, site_id, pose, now, reason):
        site = next(s for s in self.sites if s.id == site_id)
        self._site_id, self._site_started = site_id, None
        self._scheduler_selection_serial = getattr(self.scheduler, 'selection_serial', None)
        self.site_state, self.sched_reason = 'travel', reason
        self.patrol.index = self.sites.index(site)
        self.patrol._transition(PatrolState.MOVE_NEXT, now, reason)
        self.fsm.yield_to_patrol(now)
        if self.fsm.last_cast_time is not None and now < self.fsm.last_cast_time + self.fsm.interval_s:
            self.fsm.state = CombatState.COOLDOWN
        self.travel.start(site, pose, now)
        self._leg_prediction = self.costs.predict_leg(pose.get('platform'), pose.get('x'),
                                                     site.platform_id, site.anchor_x)

    def _dynamic_arrived(self, now):
        self.site_state, self._site_started = 'engage', now
        self.patrol.visited.add(self.travel.site.platform_id)
        self.patrol.visited_points.add(self.patrol.index)
        self.patrol._transition(PatrolState.COMBAT, now, 'site_arrived')
        self.scheduler.on_arrived(self._site_id, now)

    def _site_action(self, action, perception):
        if action.kind not in ('walk', 'navigate'):
            return action
        site = next((s for s in self.sites if s.id == self._site_id), None)
        site = self._execution_site(site)
        pid = site.platform_id if site else perception['pose'].get('platform')
        if perception['pose'].get('platform') != pid:
            return None  # 掉层由有总预算的Travel回站，不派发错误平台的横移。
        if site is None and (action.kind != 'walk' or action.platform_id != pid):
            return None  # 无工作点留守只允许当前安全平台避绳/攻击纠偏，不跨层追逐。
        platform = self.core.motion.graph.platforms[pid]
        lo, hi = site.window if site else (platform.x_min+self.cfg['motion']['edge_margin'],
                                         platform.x_max-self.cfg['motion']['edge_margin'])
        goal = max(lo, min(hi, action.x))
        candidates = [goal, lo, hi]
        # 跨层目标需要在本站窗口内寻找可打站位，不能导航到怪物所在层。
        if action.platform_id != pid:
            step = self.cfg['sites']['sample_step_px']
            candidates += [lo+i*step for i in range(int((hi-lo)/step)+1)]
        candidates = [x for x in rope_safe_positions(candidates, platform, self.core.motion.graph, self.cfg)
                      if lo <= x <= hi]
        if not candidates:
            return None
        mobs = live_mobs(perception)
        best = min(candidates, key=lambda x: (-coverage_at(mobs, x, platform.surface_y_at(x),
                       selected_skill(self.cfg), self.cfg['combat']['attack_range_margin_px']),
                       abs(x-perception['pose']['x']), abs(x-goal)))
        return CombatAction('walk', pid, best, action.track_id, action.timeout_s)

    def _site_observation_action(self, site, perception):
        """局部视野不足时先回锚点，再在安全窗口内补看；移动本身不是清空证据。"""
        if self.strategy == 'three_anchor':
            return None  # 三点主环不为局部视野不足反复横移，清债不足如实保留。
        pose = perception['pose']
        if (pose.get('platform') != site.platform_id or pose.get('grounded') is not True
                or pose.get('rope') is not None or {'jump', 'up', 'down'} & self.core.driver.active
                or self.memory.site_states[site.id].visible_fraction >= self.cfg['view']['observe_min_fraction']):
            return None
        tolerance = self.cfg['motion']['walk_tolerance']
        platform = self.core.motion.graph.platforms[site.platform_id]
        lo, hi = site.window
        if abs(pose['x']-site.anchor_x) > tolerance:
            target = site.anchor_x
        else:
            candidates = rope_safe_positions([lo, hi], platform, self.core.motion.graph, self.cfg)
            def fraction(x):
                # 假设站到 x：视野矩形以人物识别给出的脚底世界坐标为锚点（06A §10.4），
                # 所以这里必须把 self 的世界坐标一起假设过去，否则算出来的仍是原地视野。
                y = platform.surface_y_at(x)
                shifted = dict(perception, pose=dict(pose, x=x, feet_y=y),
                               self=dict(perception.get('self') or {}, feet_world=(x, y)))
                return visible_fraction(lo, hi, platform.surface_y_at, view_rect(shifted, self.cfg), self.cfg)
            candidates = [x for x in candidates if lo <= x <= hi and abs(x-pose['x']) > tolerance]
            if not candidates:
                return None
            target = max(candidates, key=lambda x: (fraction(x), -abs(x-pose['x'])))
            if fraction(target) <= self.memory.site_states[site.id].visible_fraction:
                return None
        if not lo <= target <= hi:
            return None
        return CombatAction('walk', site.platform_id, target)

    def _dynamic_events(self):
        for machine in (self.fsm, self.patrol, self.memory, self.scheduler):
            while machine.events:
                event = machine.events.popleft()
                self._record(event if isinstance(event, dict) else asdict(event))
        for event in self.travel.events:
            self._record(event)
        self.travel.events.clear()

    def _dynamic_tick(self, perception, now):
        self._status_now = now
        self.memory.observe(perception, view_rect(perception, self.cfg), now)
        pose = perception['pose']
        inside = (can_attack(perception) and self.fsm.allows_range_interrupt(perception)
                  and any(m.get('in_range') for m in live_mobs(perception)))
        if (self.worker and self._owner in ('combat', 'site_return') and self._action_kind == 'walk'
                and pose.get('platform') != self._action_platform):
            self._cancel_action('site_pose_changed')
            self._dynamic_events()
            return
        if self.site_state != 'travel' and self._site_id is not None:
            site = next(s for s in self.sites if s.id == self._site_id)
            if pose.get('platform') != site.platform_id and self.worker is None:
                self._select_site(self._site_id, pose, now, 'return_to_site')
        if self.worker and now-self._action_started >= self._action_timeout:
            self._cancel_action('action_timeout')
        if self.site_state == 'travel' and self.travel.failure_reason:
            self.scheduler.on_nav_failure(self._site_id, now)
            self._site_id = None
            self.site_state, self._site_started = 'camp', None
            self.fsm.yield_to_patrol(now)
        owed = any(self.memory.debt_age(i, now) > self.cfg['sched']['max_uncleared_s']-
                   self.cfg['sched']['debt_lead_s'] for i in self.memory.spawn_states)
        cleared = self._site_id is not None and self.memory.site_clear(self._site_id, now)
        if cleared and self._site_id not in self._clear_reported:
            self._clear_reported.add(self._site_id)
            self._record({'timestamp': now, 'kind': 'site_cleared', 'site_id': self._site_id,
                          'reason': 'local_empty_window'})
        elif not cleared:
            self._clear_reported.discard(self._site_id)
        dwell = self._site_started is not None and now-self._site_started >= self.cfg['sites']['max_dwell_s']
        triangle = self.strategy == 'three_anchor'
        if not triangle and dwell and not cleared and self.worker is None and self.site_state != 'travel' and not self._driveby:
            state = self.memory.site_states[self._site_id]
            recent = state.last_kill is not None and 0 <= now-state.last_kill <= self.cfg['sched']['stay_horizon_s']
            if owed or not recent:
                self.scheduler.on_dwell_timeout(self._site_id, now)
                # 无其它可去的点时保留债务并开始下一次有界尝试，避免每tick重复超时。
                self._site_started = now
        if not self._driveby and ((triangle and self.worker is None and self.site_state != 'travel')
                                  or (not triangle and (self.site_state != 'travel' or owed))):
            if triangle or self._site_id is None or self.site_state == 'camp' or cleared or dwell or owed:
                current = self._site_id if self._site_started is not None else None
                decision = self.scheduler.select_next(self.memory, self.costs, pose, current, now)
                phase_changed = (triangle and decision.reason in ('main_ring', 'supplement')
                                 and decision.reason != self.sched_reason)
                visit_changed = triangle and getattr(self.scheduler, 'selection_serial', None) != self._scheduler_selection_serial
                self.sched_reason = decision.reason
                if decision.reason == 'all_sites_unreachable':
                    self.stop_session(decision.reason); return
                if decision.site_id is not None and (decision.site_id != self._site_id or phase_changed or visit_changed):
                    if self.worker is None:
                        self._select_site(decision.site_id, pose, now, decision.reason)
                    elif self._action_kind != 'cast' and self.travel.can_interrupt(pose, self.core.driver.active):
                        self._cancel_action('dynamic_departure')
                elif decision.reason == 'camp' and self.site_state != 'travel':
                    self.site_state = 'camp'
                    self.patrol._transition(PatrolState.WAIT_SPAWN, now, 'camp')
                elif cleared and self.site_state != 'travel':
                    self.site_state = 'clear'
        if self.site_state == 'travel':
            cooldown_ready = self.fsm.last_cast_time is None or now >= self.fsm.last_cast_time + self.fsm.interval_s
            if (not self._driveby and inside and self.caster.ready(now) and cooldown_ready
                    and self.travel.can_interrupt(pose, self.core.driver.active)):
                self.travel.suspend(now)
                self._driveby = True
                self._record({'timestamp': now, 'kind': 'driveby_requested', 'site_id': self._site_id,
                              'phase': 'requested', 'hop_index': self.travel.hop_index})
                if self.worker:
                    self._cancel_action('priority_attack')
                else:
                    self.fsm.yield_to_patrol(now)
            if self._driveby:
                if self.worker is None:
                    filtered = dict(perception, mobs=[m for m in live_mobs(perception) if m.get('in_range')])
                    self.fsm.update(filtered, now)
                    action = self.fsm.get_action()
                    if action and action.kind == 'cast':
                        self._submit(action, 'combat', now)
                    else:
                        self.fsm.yield_to_patrol(now)
                        self._driveby = False
                        self.travel.resume(pose, now)
            elif self.worker is None:
                # 冷却中可恢复移动；FSM仍持有真实施法时间，攻击不能提前。
                if self.fsm.state == CombatState.COOLDOWN:
                    self.fsm.update(dict(perception, mobs=[]), now)
                action = self.travel.next_action(pose, now)
                if action:
                    self._submit(action, 'travel', now)
                elif self.travel.done:
                    self._dynamic_arrived(now)
        else:
            self._stop_in_range_walk(perception, now)
            if (self.worker and self._action_kind == 'walk'
                    and (self._owner == 'site_return' or
                         (self._owner == 'combat' and self.fsm.state == CombatState.ATTACK))
                    and inside and self.caster.ready(now) and not {'jump', 'up', 'down'} & self.core.driver.active
                    and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None)):
                self._cancel_action('priority_attack')
            site = next((s for s in self.sites if s.id == self._site_id), None)
            site = self._execution_site(site)
            filtered = (combat_view(perception, self.fsm, self.core.motion.graph, self.cfg, site=site)
                        if site else dict(perception, mobs=[m for m in live_mobs(perception) if m.get('in_range')]))
            # 只给M5站位规划使用本站平台；全图记忆仍保留原帧的真实层归属。
            # 可从本站打到的邻层怪，不要求存在通往怪物层的M3路径。
            if site:
                filtered = dict(filtered, mobs=[dict(m, platform_id=site.platform_id)
                                                if not m.get('in_range') else m for m in filtered['mobs']])
            self.fsm.update(filtered, now)
            if self.fsm._action and self.fsm._action.kind == 'cancel':
                self.fsm.get_action(); self._cancel_action('combat_interrupt')
            if self.worker is None and self.fsm._action:
                requested = self.fsm.get_action()
                action = self._site_action(requested, perception)
                if action:
                    self.fsm.in_flight = action
                    self._submit(action, 'combat', now)
                else:
                    self.fsm.in_flight = None
            if self.worker is None and site and not inside and self.fsm.state == CombatState.IDLE:
                action = self._site_observation_action(site, perception)
                if action:
                    self._record({'timestamp': now, 'kind': 'site_observation_move', 'site_id': site.id,
                                  'platform_id': site.platform_id, 'x': action.x})
                    self._submit(action, 'site_return', now)
        signature = (self.fsm.state, self.site_state, self.fsm.stats.total_casts, len(self.patrol.visited))
        if signature != self._last_signature:
            self._progress, self._last_signature = now, signature
        self._note_motion_progress(now)
        self._dynamic_events()

    def _prepare_sweep(self):
        from src.combat.sweep_cache import load_or_build_route
        graph = self.core.motion.graph
        spawns = load_spawns(self.map_doc, graph, self.cfg)
        costs = None
        if self.cfg['sweep'].get('online_costs', False):
            costs = CostModel(graph, self.cfg, self.core.runtime/'combat'/self.cfg['costs']['file'],
                              signature=str(self.map_doc.get('map_id', 'unknown')))
        route = load_or_build_route(self.map_doc, graph, self.cfg, costs,
                                   self.core.runtime/'combat'/'sweep_plans')
        return spawns, route, costs

    def _routes_directory(self):
        if self.routes_dir is not None:
            return Path(self.routes_dir)
        map_dir = getattr(self.core, 'map_dir', None) or (
            Path(__file__).resolve().parents[2]/'data'/'maps'/str(self.cfg['bot']['map_id']))
        return Path(map_dir)/self.cfg['patrol_route']['routes_dir']

    def _topology_signature(self):
        """当前拓扑签名；地图目录不可用时返回None，路线一律按点选位置重新定位。"""
        from src.combat.patrol_route import topology_signature
        map_dir = getattr(self.core, 'map_dir', None)
        try:
            return topology_signature(map_dir, self.cfg) if map_dir else None
        except OSError:
            return None

    def _prepare_patrol_route(self, source):
        """用户指定平台的巡逻路线：替换自动规划的点序，执行仍由SweepRoute完成（规格§4.4）。"""
        from src.combat.patrol_route import (PatrolRoute, RouteError, guard_summary, load_route,
                                             resolve_route, route_from_dict)
        from src.combat.sweep import SweepRoute, _static_spawns
        graph = self.core.motion.graph
        if isinstance(source, PatrolRoute):
            route = source
        elif isinstance(source, dict):
            route = route_from_dict(source)
        elif isinstance(source, str):
            route = load_route(source, self._routes_directory())
        else:
            raise RouteError(f'route 必须是路线名或路线对象：{type(source).__name__}')
        map_id = str(self.cfg['bot']['map_id'])
        self._edge_guard = self.edge_guard_context()
        resolved = resolve_route(route, graph, map_id, self._topology_signature(), self.cfg,
                                 self._edge_guard)
        if route.patrol_mode not in ('single', 'multi', 'anchor'):
            raise RouteError(f'巡逻模式必须是 single、multi 或 anchor：{route.patrol_mode!r}')
        plan = resolved.plan
        seconds = plan.loop_seconds if plan and not plan.errors else math.inf
        transition = plan.transition_seconds if plan and not plan.errors else 0.
        if not math.isfinite(seconds):
            raise RouteError('路线无法闭环：每圈预计耗时不可用，请检查各段是否有路径')
        spawns = load_spawns(self.map_doc, graph, self.cfg)
        costs = None
        if self.cfg['sweep'].get('online_costs', False):
            costs = CostModel(graph, self.cfg, self.core.runtime/'combat'/self.cfg['costs']['file'],
                              signature=map_id)
        anchor = resolved.anchor
        # 定点模式平时只有站位点一个路线点（沿用单点守点），定时巡逻时才换成两端点。
        sweep = SweepRoute([anchor.point] if anchor else resolved.points, graph, self.cfg, transition,
                           _static_spawns(spawns, set(resolved.platform_ids), graph, self.cfg), tower=())
        sweep.precise_arrival = route.patrol_mode in ('single', 'anchor')
        sweep.anchor_plan = anchor
        sweep.costs, sweep.tower_spawn_ids = costs, set()
        sweep.lap_by_coverage = True
        sweep.hazard_store = None
        if self.cfg['sweep'].get('hazard_enabled', False):
            # 运行期风险点提示保留；不调用adjust_plan，用户路线点不被平移。
            from src.combat.sweep_hazards import HazardStore
            sweep.hazard_store = HazardStore(map_id, self.core.runtime/'combat'/'map_hazards')
        sweep.patrol_route = {'name': route.name, 'patrol_mode': route.patrol_mode,
                              'platforms': list(resolved.platform_ids), 'x_ranges': resolved.x_ranges,
                              'remapped': resolved.remapped, 'warnings': list(resolved.warnings),
                              'legs': [{'from_platform': leg.from_platform, 'to_platform': leg.to_platform,
                                        'seconds': leg.seconds, 'via': list(leg.platforms)}
                                       for leg in (plan.legs if plan else [])],
                              'loop_seconds': round(seconds, 3) if math.isfinite(seconds) else None,
                              'edge_guard': guard_summary(plan)}
        if anchor:
            sweep.patrol_route['anchor'] = anchor.summary()
        return spawns, sweep, costs

    def edge_guard_context(self):
        """防击落内缩所需的出生点；每次解析路线新建，运行时加收只在本次会话内有效。"""
        from src.combat.edge_guard import context_from_map
        graph = getattr(self.core.motion, 'graph', None)
        if graph is None:
            return None
        try:
            return context_from_map(self.map_doc, graph, self.cfg)
        except ValueError:
            log.exception('出生点无法归属平台，防击落内缩不启用')
            return None

    def _edge_guard_fall(self, now):
        """离开路线前最后站在某路线平台的端点附近：记一次该端被击落，满次数后本会话加收一次。"""
        from src.combat.edge_guard import platform_guard, settings
        last, context = self._patrol_last_on, self._edge_guard
        if last is None or context is None:
            return
        pid, x = last
        graph = self.core.motion.graph
        platform = graph.platforms.get(pid)
        opts = settings(self.cfg)
        if platform is None or not opts['enabled']:
            return
        side = 'left' if x-platform.x_min <= platform.x_max-x else 'right'
        if abs(x-(platform.x_min if side == 'left' else platform.x_max)) > opts['near_spawn_px']:
            return  # 不是在端点附近掉的（跳跃失败等），不算击落
        key = (pid, side)
        self._edge_falls[key] = self._edge_falls.get(key, 0)+1
        extra = context.runtime_extra.get(key, 0.)
        if (self._edge_falls[key] < opts['runtime_after_falls']
                or extra+opts['runtime_step_px'] > opts['runtime_max_px']):
            return
        route = self._custom_route
        before = platform_guard(graph, pid, self.cfg, route['platforms'], context)
        context.runtime_extra[key] = extra+opts['runtime_step_px']
        after = platform_guard(graph, pid, self.cfg, route['platforms'], context)
        old, new = getattr(before, side).inset, getattr(after, side).inset
        if new <= old:
            context.runtime_extra[key] = extra   # 已到上限，不再记加收
            return
        self._edge_falls[key] = 0
        self._apply_edge_guard(pid, after)
        self._record({'timestamp': now, 'kind': 'edge_guard_adjust', 'platform_id': pid, 'side': side,
                      'inset_px': new, 'previous_px': old, 'cap_px': after.cap,
                      'runtime_extra_px': context.runtime_extra[key]})

    def _apply_edge_guard(self, pid, guard):
        """只改该平台路线点的 x，点序与圈数统计不变；跨度不足以分两端时不改。"""
        if self._anchor is not None:
            return  # 定点端点由技能覆盖计算，不参与运行时防击落内缩。
        from src.combat.patrol_route import guard_entry, single_platform_points
        route = self._custom_route
        index = route['platforms'].index(pid)
        x_range = route['x_ranges'][index] if route.get('x_ranges') else None
        points = single_platform_points(self.core.motion.graph, pid, self.cfg, x_range,
                                        (guard.left.inset, guard.right.inset),
                                        spawn_xs=self._edge_guard.spawn_xs.get(pid, []) if self._edge_guard else [],
                                        short_walk=route.get('patrol_mode') == 'single',
                                        avoid_rope=route.get('patrol_mode') != 'single')
        if self._anchor:
            # 定点只改定时巡逻端点；站位点在平台中部不受端点内缩影响。
            if len(points) == 2:
                self._anchor.set_sweep_points(points)
                if self._anchor.state == 'sweep':
                    self._anchor_route(points)
            for entry in route.get('edge_guard', []):
                if entry['platform_id'] == pid:
                    entry.update(guard_entry(pid, guard))
            return
        mine = [i for i, p in enumerate(self.sweep.main) if p.platform_id == pid]
        if len(points) != 2 or len(mine) != 2:
            return
        a, b = mine
        left_first = self.sweep.main[a].x <= self.sweep.main[b].x
        self.sweep.main[a], self.sweep.main[b] = (points[0], points[1]) if left_first else (points[1], points[0])
        if self.patrol:
            self.patrol.route = [PatrolPoint(p.platform_id, p.x, 0) for p in self.sweep.main]
        for entry in route.get('edge_guard', []):
            if entry['platform_id'] == pid:
                entry.update(guard_entry(pid, guard))

    # ---- 指定路线掉落回归（规格§4.6） ----

    def _patrol_reset(self, pose):
        self._patrol_off_since = None
        self._patrol_off_platform = None
        self._patrol_last_on = None
        self._edge_falls = {}
        self._patrol_leg = None
        self._patrol_off_count, self._patrol_last_off = 0, None
        if self._custom_route and isinstance(pose.get('platform'), int) and pose.get('rope') is None:
            # 从路线外平台启动属于正常接入：起点到目标的规划途经平台不算掉落。
            self._patrol_leg = (None, self._patrol_leg_platforms(pose['platform'], pose['x']))

    def _patrol_leg_platforms(self, pid, x):
        plan = self.sweep._plan(pid, x, self.sweep.current)
        return (set(plan.platforms) if plan else set()) | {pid}

    def _patrol_on_route(self, pid, x):
        from src.combat.sweep_motion import same_surface
        match = float(self.cfg['sweep'].get('surface_match_px', 0.))
        return any(same_surface(self.core.motion.graph, rp, pid, x, match)
                   for rp in self._custom_route['platforms'])

    def _patrol_navigation_view(self, now, perception=None):
        """回归只依赖新鲜可信的 M3，不借用遮挡/过期的主视口感知位置。

        落地状态每拍只在这里更新一次（06B §9.9）：本拍后面的施法门控直接复用 ``_tick_grounded``，
        不再用同一帧重新起算。小地图不可信只让导航视图不可用，不清零落地计时。
        """
        self._tick_grounded = None
        if not self._get_pose:
            return self._snapshot_navigation_view(now, perception)
        self._ground_pose = None
        self._tick_grounded = self._grounded()
        pose = self._ground_pose if self._ground_pose is not None else self._get_pose()
        observed_at = max(now, time.perf_counter())  # M3 may publish a newer frame after this tick began.
        mm = getattr(pose, 'minimap', None)
        confidence = self.cfg['perception'].get('self_tracking', {}).get('min_dot_confidence', .7)
        valid = (pose is not None and pose.ok and mm is not None and mm.ok
                 and not mm.ambiguous and not mm.offset_from_hold and mm.confidence >= confidence
                 and all(isinstance(v, (int, float)) and math.isfinite(v)
                         for v in (pose.t, pose.raw_x, pose.raw_y, pose.x, pose.feet_y))
                 and 0 <= observed_at-pose.t <= self.cfg['motion']['pose_timeout'])
        if not valid:
            return None
        view = {'ok': True, 'x': pose.x, 'feet_y': pose.feet_y, 'raw': [pose.raw_x, pose.raw_y],
                'platform': pose.platform_id, 'rope': pose.rope_id}
        return {'pose': dict(view, timestamp=pose.t, grounded=self._tick_grounded)}

    def _snapshot_navigation_view(self, now, perception):
        """没有接入动作控制器（无 M3 实时定位）时，退回感知快照里同帧的小地图定位，同样的可信门槛。"""
        pose = (perception or {}).get('pose') or {}
        ts = (perception or {}).get('timestamp')
        mm = pose.get('minimap')
        confidence = self.cfg['perception'].get('self_tracking', {}).get('min_dot_confidence', .7)
        trusted = mm is None or (not mm.get('ambiguous') and not mm.get('held')
                                 and float(mm.get('confidence', 1.)) >= confidence)
        valid = (pose.get('ok') and trusted and finite_position((pose.get('x'), pose.get('feet_y')))
                 and isinstance(ts, (int, float)) and math.isfinite(ts)
                 and 0 <= now-ts <= self.cfg['motion']['pose_timeout'])
        if not valid:
            return None
        grounded = pose.get('grounded', isinstance(pose.get('platform'), int) and pose.get('rope') is None)
        return {'pose': dict(pose, timestamp=ts, grounded=grounded is True)}

    def _patrol_watch(self, perception, now):
        """落地在路线外且不在本段规划途经平台上持续确认时长后，改为回到最近的路线点。"""
        if not self._custom_route:
            return
        pose = perception.get('pose', {})
        pid, x = pose.get('platform'), pose.get('x')
        if not isinstance(pid, int) or pose.get('rope') is not None or x is None:
            self._patrol_off_since = None     # 空中、挂绳不判定，等落地
            return
        if self._patrol_on_route(pid, x):
            self._patrol_off_since = None
            if pid in self._custom_route['platforms']:
                self._patrol_last_on = (pid, x)
            key = (pid, self.sweep.phase, self.sweep.index)
            if self._patrol_leg is None or self._patrol_leg[0] != key:
                self._patrol_leg = (key, self._patrol_leg_platforms(pid, x))
            return
        if self._patrol_leg is None:
            self._patrol_leg = (None, self._patrol_leg_platforms(pid, x))
            return
        if pid in self._patrol_leg[1]:
            self._patrol_off_since = None
            return
        if self._patrol_off_since is None or self._patrol_off_platform != pid:
            self._patrol_off_since = pose.get('timestamp', now)
            self._patrol_off_platform = pid
            return
        if (pose.get('grounded') is not True or
                pose.get('timestamp', now)-self._patrol_off_since < self.cfg['patrol_route']['off_route_confirm_s']):
            return
        self._patrol_off_since = None
        if self.worker:
            self._cancel_action('patrol_off_route')
        self._edge_guard_fall(now)
        if self._anchor:
            self._anchor.begin_return(now)
            self._anchor_route([self._anchor.plan.point])
            while self._anchor.events:
                self._record(self._anchor.events.pop(0))
        elif self.cfg['patrol_route'].get('rejoin_nearest', True):
            self.sweep.start({'platform': pid, 'x': x})
        target = self.sweep.current
        plan = self.sweep._plan(pid, x, target)
        self._patrol_leg = (('return', pid), (set(plan.platforms) if plan else set()) | {pid})
        self._patrol_off_count += 1
        self._patrol_last_off = {'platform': pid, 'x': x, 'timestamp': now}
        self._sweep_hold_until = None
        self._record({'timestamp': now, 'kind': 'patrol_off_route', 'from_platform': pid, 'x': x,
                      'to_point': {'platform_id': target.platform_id, 'x': target.x},
                      'estimate_s': round(plan.total_time, 3) if plan else None})
        # 掉落回归不再自己派发动作，改为提交线索由统一脱困处理（06B §9.6）
        self.recovery.report(Clue('off_route', now, {
            'platform_id': pid, 'x': x,
            'target': {'platform_id': target.platform_id, 'x': target.x},
            'no_path': plan is None}))

    def _patrol_route_status(self):
        extra = {'anchor': self._anchor.status(self._status_now)} if self._anchor and self._status_now else {}
        recovery = self.recovery.status()
        returning = recovery.primary == 'off_route' and recovery.state == 'active'
        return dict(self._custom_route, off_route_count=self._patrol_off_count,
                    last_off_route=self._patrol_last_off, returning=returning,
                    return_remaining_s=(max(0., recovery.budget_s-recovery.elapsed_s)
                                        if returning else None),
                    **extra)

    # ---- 单平台定点（M8_ANCHOR_PATROL_SPEC §2） ----

    def _platform_patrol_no_rope(self):
        return self._anchor is not None or bool(self._custom_route and
            self._custom_route.get('patrol_mode') == 'single')

    def _anchor_route(self, points):
        """替换扫荡路线点：定点时只有站位点，定时巡逻时为两端点；圈数统计保留。"""
        route = self.sweep
        route.precise_arrival = True  # 定点短巡逻必须实际到点，不能用连续行走的宽松到点半径。
        route.main = list(points)
        route.phase, route.index, route.tower_index = 'main', 0, 0
        route._main_progress = 0
        route._lap_reached.clear()
        self.patrol.route = [PatrolPoint(p.platform_id, p.x, 0) for p in route.main]
        self.patrol.index = 0
        self.patrol.visited_points.clear()

    def _anchor_tick(self, perception, now, in_range):
        """推进定点状态机；返回本 tick 是否允许按路线点派发移动。"""
        anchor, pose = self._anchor, perception['pose']
        pid, x = pose.get('platform'), pose.get('x')
        on_platform = (isinstance(pid, int) and pose.get('rope') is None and x is not None
                       and self._patrol_on_route(pid, x))
        chase = ()
        if anchor.plan.chase_on_platform and on_platform:
            tolerance = self.cfg['combat']['platform_tolerance_px']
            chase = [m['world'][0] for m in live_mobs(perception) if not m.get('in_range')
                     and mob_platform(m, self.core.motion.graph, tolerance) == anchor.plan.point.platform_id]
        busy = self.worker is not None
        cancellable = busy and self._action_kind == 'walk' and self._owner in ('sweep', 'anchor_chase')
        reposition = (cast_reposition_x(perception, self.core.motion.graph, self.cfg)
                      if self._anchor is None and on_platform and in_range else None)
        command = anchor.update(now, on_platform=on_platform, x=x if x is not None else math.nan,
                                engaged=bool(in_range), busy=busy, cancellable=cancellable, chase=chase,
                                reposition=reposition)
        while anchor.events:
            self._record(anchor.events.pop(0))
        if command == 'cancel':
            self._cancel_action('anchor_sweep')
        elif command == 'sweep':
            self._anchor_route(anchor.plan.sweep_points)
            self.sweep.start(pose)
        elif command == 'anchor':
            self._anchor_route([anchor.plan.point])
        elif isinstance(command, tuple) and command[0] == 'chase' and not busy and self._sweep_hold_until is None:
            speed = self.cfg['physics']['walk_speed']
            goal = command[1]
            if reposition is None and self._anchor is None:
                # 追怪落点也不能停在绳顶禁施法区（cast_reposition_x 会让施法一直跳过）。
                platform = self.core.motion.graph.platforms[pid]
                goal = min(rope_safe_positions([goal], platform, self.core.motion.graph, self.cfg),
                           key=lambda c: abs(c-goal))
            self._sweep_kind = 'walk'
            self._submit(CombatAction('walk', pid, goal, timeout_s=abs(goal-x)/speed*2.+5.),
                         'anchor_chase', now)
            self._record({'timestamp': now, 'kind': 'anchor_chase', 'x': x, 'goal_x': goal,
                          'reason': 'rope_clear' if reposition is not None else 'mob_on_platform'})
        return anchor.moves

    def _select_sweep_skill(self):
        name = self.cfg['combat'].get('skill', 'thunderbolt')
        self.caster.skill_name = name
        self.caster.interval_s = cast_interval_s(self.cfg, name)

    def _enable_sweep_adaptive(self, cold):
        graph = self.core.motion.graph
        tower = self.sweep.tower_spawn_ids
        self.memory = MobMemory(self.spawns, [], graph, self.cfg, self._session_started)
        self._sweep_adaptive = SweepAdaptive(self.cfg, tower, self._session_started, cold)
        self._sweep_seen_laps, self._sweep_seen_towers = self.sweep.laps, self.sweep.tower_runs

    def _sweep_extra_status(self):
        result = {'attributed_kills': self._sweep_attributed_kills}
        if self._sweep_adaptive:
            result.update(self._sweep_adaptive.status())
            result['attributed_kills'] = self._sweep_attributed_kills
            result['debt'] = {str(i): {'debt_age': self.memory.debt_age(i, self._status_now),
                'max_interval_s': max(s.max_interval, self.memory.debt_age(i, self._status_now)),
                'clear_count': s.clear_count} for i, s in self.memory.spawn_states.items()}
        return result

    def _sweep_observe(self, perception, now):
        if not self._sweep_adaptive:
            return
        rect = view_rect(perception, self.cfg)
        self.memory.observe(perception, rect, now)
        while self.memory.events:
            self._record(self.memory.events.popleft())
        visible = {s.id for s in self.spawns if s.id in self._sweep_adaptive.tower_spawns and rect
                   and visible_fraction(*s.zone, self.core.motion.graph.platforms[s.platform_id].surface_y_at,
                                        rect, self.cfg) > 0}
        if visible:
            crowd = sum(bool(self.memory.tracks.get(m['track_id'], {}).get(
                'spawn_candidates', self.memory.spawn_candidates(
                    mob_platform(m, self.core.motion.graph, self.cfg['combat']['platform_tolerance_px']),
                    m['world'][0], m.get('mob_id'))) & visible) for m in live_mobs(perception))
            self._sweep_adaptive.observe_crowd(crowd, now)

    def _sweep_boundary(self, now):
        route, adaptive = self.sweep, self._sweep_adaptive
        if route.tower_runs != self._sweep_seen_towers:
            self._sweep_seen_towers = route.tower_runs
            if adaptive:
                self._sweep_tower_returning = True
        if route.laps == self._sweep_seen_laps:
            return
        self._sweep_seen_laps = route.laps
        if adaptive:
            effect = adaptive.main_lap(now, self._sweep_attributed_kills)
            if effect:
                self._record(effect)
        self._sweep_rebuild_boundary(now)
        route = self.sweep
        if adaptive:
            plan = getattr(route, 'plan', None)
            seconds = plan.T_tower if plan else 0.
            decision = adaptive.decide(self.memory, now, seconds, route.laps)
            self._record({'timestamp': now, 'kind': 'sweep_tower_decision', **decision})
            if route.tower and decision['trigger']:
                route.phase, route.tower_index = 'tower', 0
                adaptive.begin_tower(now, self._sweep_attributed_kills)
        elif self._sweep_learning and self._sweep_learning.calibrating(route.laps):
            route.phase, route.tower_index = 'main', 0

    def _sweep_rebuild_boundary(self, now):
        if not self._sweep_learning or self._custom_route:
            return  # 用户指定路线不能被自动规划结果替换
        if self._sweep_rebuilt is not None:
            new, self._sweep_rebuilt = self._sweep_rebuilt, None
            old = self.sweep
            # 后台快照仅用于规划，执行超时应继续使用会话里的实时成本。
            new.costs = self.costs
            new.laps, new.arrivals, new.tower_runs, new.skipped = old.laps, old.arrivals, old.tower_runs, old.skipped
            self.sweep = new
            self.patrol.route = [PatrolPoint(p.platform_id, p.x, 0) for p in new.main]
            self.patrol.index = 0
            self.patrol.visited_points.clear()
            self._record({'timestamp': now, 'kind': 'sweep_route_rebuilt',
                          'old_T_main': old.plan.T_main, 'new_T_main': new.plan.T_main})
            if self._sweep_adaptive:
                self._sweep_adaptive.tower_spawns = set(new.tower_spawn_ids)
            return
        if self._sweep_rebuild and self._sweep_rebuild.is_alive():
            return
        plan = getattr(self.sweep, 'plan', None)
        if not plan or not self._sweep_learning.should_rebuild(self.sweep.main, plan.T_main, at_boundary=True):
            return
        snapshot, generation = self.costs.snapshot(), self._start_generation

        def rebuild():
            from src.combat.sweep_cache import load_or_build_route
            try:
                new = load_or_build_route(self.map_doc, self.core.motion.graph, self.cfg, snapshot,
                    self.core.runtime/'combat'/'sweep_plans', rebuild=True)
                with self._lock:
                    if self.running and self._start_generation == generation:
                        self._sweep_rebuilt = new
            except Exception:
                log.exception('扫荡后台路线重建失败，保留现有路线')
        self._sweep_rebuild = threading.Thread(target=rebuild, name='SweepPlan', daemon=True)
        self._sweep_rebuild.start()

    def _sweep_skip_tower(self, now, reason):
        """塔楼补环点反复不可达只跳过该点；主环失败返回False由调用方停止。"""
        if self.sweep.phase != 'tower':
            return False
        point = self.sweep.current
        self.sweep.skip()
        self._sweep_failures = 0
        self._record({'timestamp': now, 'kind': 'sweep_tower_skip', 'platform_id': point.platform_id,
                      'x': point.x, 'reason': reason})
        self._sweep_boundary(now)
        return True

    def _sweep_arrived(self, now, source):
        point = self.sweep.last_point
        if self._anchor:
            self._anchor.on_arrival(point)
        if self._sweep_tower_returning and point == self.sweep.main[0]:
            self._sweep_tower_returning = False
            self._sweep_adaptive.end_tower(now, self._sweep_attributed_kills)
        self.patrol.visited.add(point.platform_id)
        if point in self.sweep.main:  # 巡逻状态只登记主环点；塔楼点另由sweep状态统计
            self.patrol.visited_points.add(self.sweep.main.index(point))
        self.patrol.index = self.sweep.index
        self._sweep_failures = 0
        self._record({'timestamp': now, 'kind': 'sweep_waypoint', 'platform_id': point.platform_id,
                      'x': point.x, 'phase': self.sweep.phase, 'next_index': self.sweep.index,
                      'tower_index': self.sweep.tower_index, 'laps': self.sweep.laps,
                      'tower_runs': self.sweep.tower_runs, 'source': source})
        self._sweep_boundary(now)

    def _sweep_result(self, result, now):
        """导航/行走的真实失败连续计数；停下施法、改道、测谎等主动取消不计。"""
        if action_cancelled(result):
            return True
        if self.costs:
            from src.combat.sweep_learning import record_sweep_result
            record_sweep_result(self.costs, result, kind=self._action_kind,
                start_x=self._sweep_start_pose.get('x'), start_pid=self._sweep_start_pose.get('platform'),
                goal_x=self._action_x)
        if self._sweep_kind == 'walk' and result.get('ok'):
            # M3 walk_to_x按小地图定位确认到点；名牌遮挡使M4失效时也不能原地反复回走。
            if len(self.sweep.main) == 1 and self.sweep.phase == 'main':
                self.sweep.last_point = self.sweep.current
                self.sweep.arrivals += 1
            else:
                self.sweep.advance()
            self._sweep_arrived(now, 'm3_walk')
        if self._sweep_kind in ('navigate', 'walk'):
            if result.get('ok'):
                self._sweep_failures = 0
            else:
                self._sweep_failures += 1
                if (self._sweep_failures >= self.cfg['sweep']['max_nav_failures']
                        and not self._sweep_skip_tower(now, result.get('reason', ''))):
                    # 同一目标连续导航失败只提交线索；是否停止由脱困模块决定（06B §9.4）
                    self.recovery.report(Clue('navigation_failed', now, {
                        'reason': result.get('reason', ''),
                        'platform_id': self._action_platform, 'x': self._action_x,
                        'kind': self._action_kind, 'failures': self._sweep_failures}))
                    self._sweep_failures = 0
        return True

    def _sweep_cast(self, perception, now, mode):
        held = {'left', 'right'} & self.core.driver.active
        direction = next(iter(held)) if mode == 'walking' and len(held) == 1 else None
        if mode == 'walking' and self.cfg['skills'][self.caster.skill_name]['needs_facing'] and not direction:
            return False
        result = self.caster.cast(perception, direction=direction)
        if not result.get('ok'):
            return False
        self.fsm.last_cast_time = result['cast_time']
        self.fsm.stats.total_casts += 1
        self._sweep_counts[f'{mode}_casts'] += 1
        self._record({'timestamp': now, 'kind': 'cast', 'mode': mode, 'cast_time': result['cast_time'],
                      'track_ids': result['track_ids'], 'input_mode': result.get('input_mode', 'tap'),
                      'action_kind': self._action_kind if self.worker else None})
        return True

    def _sweep_unstick(self, now):
        """按住方向键而M3定位不动：小台阶竖直墙需要跳跃，地图拓扑未建模此障碍（E4）。"""
        cfg = self.cfg['sweep']
        held = {'left', 'right'} & self.core.driver.active
        pose = self._get_pose() if self._get_pose else None
        walking = bool(self.worker) and self._owner == 'sweep' and self._action_kind == 'walk'
        if not walking and pose is not None:
            walking = (self._sweep_walking({'pose': {'platform': pose.platform_id, 'rope': pose.rope_id}})
                       and self._grounded())
        if (not walking or not held or {'jump', 'up', 'down'} & self.core.driver.active
                or pose is None or not pose.ok or pose.rope_id is not None):
            self._sweep_still = None
            return
        # 攻击硬直期间角色本来不动，不能当成被台阶挡住
        if self.caster.holding:
            self._sweep_attack_at = now
        attack_at = max([t for t in (self._sweep_attack_at, self.caster.last_cast_time) if t is not None],
                        default=None)
        if attack_at is not None and now-attack_at < cfg.get('unstick_cast_grace_s', .8):
            self._sweep_still = (now, pose.x)
            return
        if self._sweep_still is None or abs(pose.x-self._sweep_still[1]) > cfg['unstick_px']:
            self._sweep_still = (now, pose.x)
            return
        direction = 1 if held == {'right'} else -1 if held == {'left'} else 0
        known = self.sweep_hazards and self.sweep_hazards.ahead(pose.platform_id, pose.x, direction,
                                                               cfg.get('hazard_jump_ahead_px', 30.))
        threshold = cfg.get('hazard_stall_s', .3) if known else cfg['unstick_after_s']
        if (now-self._sweep_still[0] < threshold
                or (self._sweep_jump_at is not None and now-self._sweep_jump_at < cfg['unstick_cooldown_s'])):
            return
        self._sweep_jump_at = now
        self._sweep_still = (now, pose.x)
        self._record({'timestamp': now, 'kind': 'sweep_unstick_jump', 'platform_id': pose.platform_id,
                      'x': pose.x, 'direction': sorted(held)})
        self.core.driver.key_down('jump')
        try:
            self._action_cancel.wait(cfg['unstick_jump_ms']/1000)
        finally:
            self.core.driver.key_up('jump')

    def _sweep_walking(self, perception):
        """连续下降的源平台接近段仍可行走施法；离开源平台后按导航门控。"""
        if not self.worker or self._owner not in ('sweep', 'anchor_chase'):
            return False
        if self._action_kind == 'walk':
            return True
        pose = perception.get('pose', {})
        ground = getattr(self, '_action_ground', None) or {self._sweep_start_pose.get('platform')}
        return (self._action_kind == 'navigate' and getattr(self, '_action_edge_id', None) is not None
                and isinstance(pose.get('platform'), int) and pose.get('rope') is None
                and pose['platform'] in ground)

    def _sweep_tick(self, perception, now):
        """蛇形扫荡：范围外怪只记录不追；平地行走中直接施法，不取消移动、不设额度。"""
        self._sweep_observe(perception, now)
        skill = self.cfg['skills'][self.caster.skill_name]
        if (self.cfg['sweep'].get('skill_generalization', False)
                or skill.get('needs_facing') or skill.get('range_source') == 'wz'):
            from src.combat.sweep_skills import sweep_cast_view
            held = {'left', 'right'} & self.core.driver.active
            moving = self._sweep_walking(perception)
            direction = next(iter(held)) if moving and len(held) == 1 else None
            perception = sweep_cast_view(perception, self.cfg, direction)
        pose, cfg = perception['pose'], self.cfg['sweep']
        point = self.sweep.current
        holding = (len(self.sweep.main) == 1 and self.sweep.phase == 'main' and self.worker is None
                   and self._anchor is None   # 定点模式的圈数只记定时巡逻，不按守点时长补计
                   and pose.get('platform') == point.platform_id
                   and abs(pose['x']-point.x) <= self.cfg['motion']['walk_tolerance'])
        if holding and self._sweep_tower_returning:
            # 单点守点不会推进waypoint；实际返回的位置也必须结束补环统计。
            self._sweep_tower_returning = False
            self._sweep_adaptive.end_tower(now, self._sweep_attributed_kills)
            self._sweep_holding_since = now
        if holding:
            if self._sweep_holding_since is None:
                self._sweep_holding_since = now
            seconds = max(cfg.get('holding_lap_s', self.cfg['spawn']['respawn_tau_s']),
                          cfg.get('min_loop_s', 5.))
            if now-self._sweep_holding_since >= seconds:
                self._sweep_holding_since = now
                self.sweep.laps += 1
                self._record({'timestamp': now, 'kind': 'sweep_holding_lap', 'laps': self.sweep.laps})
                self._sweep_boundary(now)
        else:
            self._sweep_holding_since = None
        if self.worker and now-self._action_started >= self._action_timeout:
            self._cancel_action('action_timeout')
        self._sweep_unstick(now)
        vertical = bool({'jump', 'up', 'down'} & self.core.driver.active)
        in_range = [m for m in live_mobs(perception) if m.get('in_range')]
        walking = self._sweep_walking(perception)
        if pose.get('grounded') is True or self._sweep_ungrounded_since is None:
            self._sweep_ungrounded_since = now
        castable = (in_range and self.caster.ready(now) and not vertical
                    and isinstance(pose.get('platform'), int) and pose.get('rope') is None
                    and (self.worker is None or walking)
                    and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None))
        if castable:
            if pose.get('grounded') is True and can_attack(perception):
                # 跳跃/空中/爬绳不施法；普通walk与连续下降的源平台接近段允许行走施法。
                mode = 'walking' if walking else ('stop' if self._sweep_hold_until is not None else 'stationary')
                if self._sweep_cast(perception, now, mode):
                    self._sweep_hold_until = None
            elif (walking and not self._action_cancel.is_set() and not self._action_chain
                  and (self._sweep_no_stop_until is None or now >= self._sweep_no_stop_until)
                  and now-self._sweep_ungrounded_since >= (cfg.get('stop_grace_s', 0.) if self.sweep.flow else 0.)):
                # 刚落地（含下台阶链的中间台）落地确认约300ms，平地上很快就能边走边打；
                # 只有持续未确认落地（斜坡）超过宽限才停步。
                # 斜坡raw_y持续变化无法通过300ms落地确认，停下后等确认再打，等待有上限。
                self._sweep_hold_until = now+cfg['max_stop_s']
                self._record({'timestamp': now, 'kind': 'sweep_stop_for_cast', 'platform_id': pose.get('platform')})
                self._cancel_action('sweep_stop_cast')
        if self._sweep_hold_until is not None and (now >= self._sweep_hold_until or not in_range):
            if now >= self._sweep_hold_until:
                self._sweep_no_stop_until = now+cfg['max_stop_s']
            self._sweep_hold_until = None
        moves = self._anchor_tick(perception, now, in_range) if self._anchor else True
        if self.worker is None and self._sweep_hold_until is None and moves:
            # 动作线程已经回收，再取M3改道惩罚快照；预走和预算须对应同一路径。
            self.sweep.navigation_penalties = dict(getattr(self.core.navigator, 'penalty', {}))
            action, kind = self.sweep.next_action(pose)
            # 途经点可能连续出现；每tick最多推进一整圈，避免退化环在同一位置无限计圈。
            for _ in range(len(self.sweep.main)+len(self.sweep.tower)
                           if self.sweep.flow else 1):
                if kind not in ('arrived', 'passed'):
                    break
                self._sweep_arrived(now, 'pose' if kind == 'arrived' else 'pass_through')
                if self._anchor and self._anchor.sweep_complete:
                    action, kind = None, 'anchor_sweep_done'   # 下一 tick 切回定点，不再派发去另一端
                    break
                action, kind = self.sweep.next_action(pose)
            if action:
                self._sweep_kind = kind
                self._submit(action, 'sweep', now)
            elif kind == 'no_path':
                self._sweep_failures += 1
                if self._sweep_failures >= cfg['max_nav_failures'] and not self._sweep_skip_tower(now, 'no_path'):
                    # 规划不出路径同样只提交线索，由脱困模块决定后续（06B §9.4）
                    self.recovery.report(Clue('navigation_failed', now, {
                        'reason': 'no_path', 'platform_id': pose.get('platform'),
                        'x': pose.get('x'), 'kind': kind, 'failures': self._sweep_failures}))
                    self._sweep_failures = 0
        signature = (self.sweep.index, self.sweep.laps, self.fsm.stats.total_casts)
        if self.caster.holding:
            self._progress = now  # Continuous input is intentional activity, not an idle action.
        if signature != self._last_signature:
            self._progress, self._last_signature = now, signature
        self._note_motion_progress(now)

    def tick(self, now=None):
        now = time.perf_counter() if now is None else now
        started = time.perf_counter()
        profile_enabled = self.cfg['combat'].get('profile_tick_details', False)
        cpu_started = time.thread_time() if profile_enabled else None
        phase_started, phases = started, {}

        def checkpoint(name):
            nonlocal phase_started
            end = time.perf_counter()
            phases[name] = round((end-phase_started)*1000, 3)
            phase_started = end

        with self._lock:
            checkpoint('lock')
            self._tick_thread = threading.get_ident()
            if self.running:
                self._status_now = now
            if self.running:
                self._check_gate(now)
            self._poll_worker(now)
            checkpoint('gate_and_worker')
            if not self.running or self.paused:
                self.caster.release()
                return
            profile = ({'thread_id': threading.get_ident(), 'phase': 'perception_and_health',
                        'sections': {}} if profile_enabled else None)
            self._tick_profile = profile
            try:
                perception = self.core.perception_status()
                if self.strategy == 'sweep' and self.sweep_hazards:
                    # 人物识别不可用只在扫荡风险里记一笔，不再作为停止条件（06B §9.8）
                    occluded = perception.get('self', {}).get('position') == 'unusable'
                    pose = self._get_pose() if self._get_pose else None
                    if occluded and pose and pose.ok:
                        if self._sweep_occluded_since is None:
                            self._sweep_occluded_since = now
                        if now-self._sweep_occluded_since > 1. and not self._sweep_occlusion_reported:
                            self._sweep_occlusion_reported = True
                            self._record({'timestamp': now, 'kind': 'sweep_perception_failure',
                                          'platform_id': pose.platform_id, 'x': pose.x})
                    else:
                        self._sweep_occluded_since = None
                        self._sweep_occlusion_reported = False
                timestamp = perception.get('timestamp')
                # 脱困的 frame_stale 只看快照本身；定位是否可用另由 nav_pose 表达（06B §3.2、§4）
                frame_fresh = self._frame_fresh(perception, now)
                # 调度有效性另外还要求定位可用；人物识别结果不再是停止条件（06B §9.3）
                valid = (frame_fresh and perception.get('pose', {}).get('ok')
                         and finite_position((perception['pose'].get('x'), perception['pose'].get('feet_y'))))
                # 所有策略每拍都构造可信小地图导航视图：它是脱困 nav_pose 的唯一来源（06B §9.9）
                navigation = self._patrol_navigation_view(now, perception)
                if not valid or (self.strategy == 'sweep' and self._custom_route):
                    raw_pose = self._get_pose() if self._get_pose else None
                    age = max(now, time.perf_counter())-raw_pose.t if raw_pose is not None else None
                    self._perception_diagnostic = {
                        'self': {k: perception.get('self', {}).get(k)
                                 for k in ('identity', 'position', 'reason')},
                        'perception_pose': perception.get('pose'), 'stale': perception.get('stale'),
                        'error': perception.get('error'), 'observation_timestamp': timestamp,
                        'navigation_pose': (raw_pose.brief() if hasattr(raw_pose, 'brief') else
                                            navigation['pose'] if navigation else None),
                        'pose_age_s': round(age, 3) if age is not None and math.isfinite(age) else None,
                        'navigation_trusted': navigation is not None,
                        'keys': sorted(self.core.driver.active),
                        'action': self._action_kind if self.worker else None,
                        'owner': self._owner if self.worker else None}
                checkpoint('perception_and_health')
                # 统一脱困：旧的 A/B 类停止入口已换成线索，这里统一观察；接管时独占本拍（06B §9.3）
                # 先用本拍新鲜定位登记移动进展，再判无进展：否则刚走出去的一步会被当成卡住
                self._note_motion_progress(now)
                # An earlier pose/rope/navigation problem must not hide a later
                # fall. Active recovery returns below before the ordinary patrol
                # watcher; merge off_route into that same episode once grounded.
                if (self.recovery.state == 'active' and self.strategy == 'sweep'
                        and self._custom_route and 'off_route' not in self.recovery.status().clues):
                    if navigation is not None:
                        self._patrol_watch(navigation, now)
                    else:
                        self._patrol_off_since = None
                self.recovery.observe(self._recovery_inputs(perception, frame_fresh, navigation, now))
                self._heartbeat(perception, navigation, now)
                while self.recovery.events:
                    event = self.recovery.events.popleft()
                    self._record(event)
                    if event.get('kind') == 'recovery_succeeded':
                        # 脱困成功收尾：补上原回归完成时该做的收尾（06B §9.6）
                        self._on_recovered(event.get('primary'), now)
                    if event.get('kind') in ('recovery_handback', 'recovery_succeeded'):
                        # 交回原任务时从现在重新计算进展，脱困耗时不能算作原任务的无进展
                        self._progress = now
                if self.recovery.state == 'failed':
                    self.stop_session('recovery_failed'); return
                if self.recovery.state == 'active':
                    self._recovery_tick(now)
                    return
                self._recovery_taken = False
                # 血量由游戏宠物补给，战斗循环不读取或判断 HP。
                if self.strategy == 'sweep' and self._custom_route:
                    if navigation is not None:
                        self._patrol_watch(navigation, now)
                    else:
                        self._patrol_off_since = None
                    if not self.running:
                        return
                if not valid:
                    self.caster.release()
                    if self.mode == 'dynamic' and self.memory:
                        self.memory.observe(perception, None, now)
                    # M4 玩家识别短时失效不取消已由 M3 小地图定位监控的移动。
                    if self.worker and self._action_kind == 'cast':
                        self._cancel_action('perception_unavailable')
                    if self.worker and now-self._action_started >= self._action_timeout:
                        self._cancel_action('action_timeout')
                    return
                if profile is not None:
                    profile['phase'] = 'ground_and_kills'
                if self._get_pose:
                    grounded = self._tick_grounded if self._tick_grounded is not None else self._grounded()
                    perception = dict(perception, pose=dict(perception['pose'], grounded=grounded))
                self.caster.maintain(perception, allowed=(
                    not bool({'jump', 'up', 'down'} & self.core.driver.active)
                    and (self.worker is None or self._action_kind in ('walk', 'cast'))
                    and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None)))
                # 此父区间包含事件输出子区间；诊断时不能把两层耗时直接相加。
                with self._measure_tick('kill_observation'):
                    for m in perception.get('mobs', []):
                        if str(m.get('action', '')).startswith('die') and m.get('track_id') not in self._kills:
                            self._kills.add(m['track_id'])
                            self.fsm.stats.total_kills += 1
                            if self._anchor:
                                self._anchor.note_kill()
                            if self.strategy == 'sweep' and (self.caster.holding or
                                    attributed_death(now, self.caster.last_cast_time)):
                                self._sweep_attributed_kills += 1
                            self._record({'timestamp': now, 'kind': 'estimated_kill', 'track_id': m['track_id']})
                checkpoint('ground_and_kills')
                if self.strategy == 'sweep':
                    if profile is not None:
                        profile['phase'] = 'sweep_dispatch_and_events'
                    self._sweep_tick(perception, now)
                    checkpoint('sweep_dispatch_and_events')
                    return
                if selected_skill(self.cfg).get('needs_facing'):
                    from src.combat.sweep_skills import sweep_cast_view
                    perception = sweep_cast_view(perception, self.cfg)
                if self.caster.holding:
                    # The game repeats the skill. Do not queue synthetic cast jobs or count hits.
                    return
                if self.mode == 'dynamic':
                    if profile is not None:
                        profile['phase'] = 'dynamic_dispatch_and_events'
                    self._dynamic_tick(perception, now)
                    checkpoint('dynamic_dispatch_and_events')
                    return
                if profile is not None:
                    profile['phase'] = 'patrol_and_combat'
                inside = (can_attack(perception) and self.fsm.allows_range_interrupt(perception)
                          and any(m.get('in_range') for m in live_mobs(perception)))
                self._stop_in_range_walk(perception, now)
                repositioning = (self._owner == 'combat' and self.worker and self._action_kind == 'walk'
                                 and self.fsm.state == CombatState.ATTACK)
                if (self.worker and (repositioning
                        or (self._owner == 'patrol' and not self.patrol.full_sweep)) and inside and self.caster.ready(now)
                        and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None)):
                    # 避绳横移一旦离开遮挡区即可施法，不必等 M3 最终停稳等待。
                    self._cancel_action('priority_attack')
                if self.worker and self._owner == 'scan':
                    if perception['pose'].get('platform') != self.patrol.current.platform_id:
                        self._cancel_action('scan_left_platform')
                    elif inside or any(mob_platform(m, self.core.motion.graph,
                            self.cfg['combat']['platform_tolerance_px']) == self.patrol.current.platform_id
                            for m in live_mobs(perception)):
                        self._cancel_action('scan_target_found')
                    elif now-self.patrol.last_fresh >= self.cfg['patrol']['idle_threshold_s']-self.period:
                        self._cancel_action('scan_deadline')
                if self.worker and now-self._action_started >= self._action_timeout:
                    self._cancel_action('action_timeout')
                # 冷却期间不启动新的移动；巡逻清完计时仍用真实帧时间更新。
                combat_busy = self.fsm.state not in (CombatState.IDLE, CombatState.FAILED, CombatState.SELECT_TARGET)
                self.patrol.update(perception, now, can_advance=not inside and not combat_busy and self.worker is None)
                travelling = self.patrol.full_sweep and self.patrol.state == PatrolState.MOVE_NEXT
                if travelling:
                    if self.worker and self._owner != 'patrol' and self._action_kind != 'cast':
                        # 不在绳上或纵向输入时打断移动；纵向动作仍受原15秒超时保护。
                        pose = perception['pose']
                        if isinstance(pose.get('platform'), int) and pose.get('rope') is None and not {'jump','up','down'} & self.core.driver.active:
                            self._cancel_action('patrol_departure')
                    if self.worker is None and self.caster.ready(now):
                        self.fsm.yield_to_patrol(now)
                        combat_busy = False
                    elif self.worker is None:
                        combat_busy = True  # 交还巡逻同样等本技能间隔，不在冷却中启动移动。
                checkpoint('patrol_and_preempt')
                if self.patrol.stop_reason:
                    self.stop_session(self.patrol.stop_reason); return
                if not travelling and (self.patrol.state == PatrolState.COMBAT or inside or self.fsm.state == CombatState.COOLDOWN
                        or self.fsm.range_recovery):
                    # 静态巡逻点负责范围外追逐；沿路范围内怪仍可立即攻击。
                    # 否则追其它平台的新怪会永久阻止当前点清完和路线覆盖。
                    filtered = combat_view(perception, self.fsm, self.core.motion.graph, self.cfg,
                                           self.patrol.current.platform_id)
                    self.fsm.update(filtered, now)
                    if self.fsm._action and self.fsm._action.kind == 'cancel':
                        self.fsm.get_action()
                        self._cancel_action('combat_interrupt')
                checkpoint('combat_fsm')
                if self.worker is None:
                    if self.fsm._action and not travelling:
                        self._submit(self.fsm.get_action(), 'combat', now)
                    elif self.patrol.state == PatrolState.MOVE_NEXT and not combat_busy:
                        action = self.patrol.get_action()
                        if action:
                            self._submit(action, 'patrol', now)
                    elif self.fsm.state == CombatState.IDLE and not self.patrol.full_sweep:
                        action = self.scanner.next_action(perception, self.patrol, now)
                        if action:
                            self._record({'timestamp': now, 'kind': 'platform_scan',
                                          'platform_id': action.platform_id, 'x': action.x})
                            self._submit(action, 'scan', now)
                checkpoint('dispatch')
                signature = (self.fsm.state, self.patrol.state, self.fsm.stats.total_casts, len(self.patrol.visited))
                if signature != self._last_signature:
                    self._progress, self._last_signature = now, signature
                self._note_motion_progress(now)
                for machine in (self.fsm, self.patrol):
                    while machine.events:
                        self._record(asdict(machine.events.popleft()))
                checkpoint('events')
            except Exception as exc:
                log.exception('战斗循环异常，停止控制')
                self.stop_session(f'combat_error: {exc}')
            finally:
                checkpoint('tail')
                self._tick_profile = None
                self.last_tick_profile = ({
                    'thread_cpu_ms': round((time.thread_time()-cpu_started)*1000, 3),
                    'sections': {key: {'wall_ms': round(values[0], 3), 'cpu_ms': round(values[1], 3),
                                       'calls': values[2]} for key, values in profile['sections'].items()}
                } if profile is not None else {})
                self.last_tick_ms = (time.perf_counter()-started)*1000
                timings=getattr(self.core,'timings',None)
                if timings is not None: timings.add('combat',self.last_tick_ms)
                self.last_tick_phases_ms = phases
                if self.last_tick_ms > self.max_tick_ms:
                    self.max_tick_ms, self.max_tick_phases_ms = self.last_tick_ms, phases
                    self.max_tick_profile = self.last_tick_profile
                if self.last_tick_ms > self.period*1000:
                    # 仅记录超时证据，不把偶发长迭代从性能统计中排除。
                    self._record({'timestamp': now, 'kind': 'tick_overrun',
                                  'duration_ms': round(self.last_tick_ms, 3), 'phases_ms': phases,
                                  'profile': self.last_tick_profile})

    def run(self):
        while not self._halt.is_set():
            started = time.perf_counter()
            deadline = started+self.period
            self.tick()
            # Clear before reading the latest keydown: a later worker callback
            # then wakes wait(), including skills faster than the base tick.
            self._wake.clear()
            with self._lock:
                if (self.running and not self.paused and not self.caster.hold_mode
                        and self.caster.last_cast_time is not None):
                    ready_at = self.caster.last_cast_time+self.caster.interval_s
                    # Wake at the input deadline, then run all normal gates again.
                    # A deadline crossed inside tick needs one immediate recheck;
                    # an already-expired deadline must not cause a busy loop.
                    if ready_at > started:
                        deadline = min(deadline, ready_at)
            self._wake.wait(max(0., deadline-time.perf_counter()))

    def shutdown(self):
        self.stop_session('core_shutdown')
        self._halt.set()
        self._wake.set()
        if self.worker:
            self.worker.join(timeout=1.)
        if self.is_alive():
            self.join(timeout=1.)
        with self._lock:
            self._poll_worker(time.perf_counter())
