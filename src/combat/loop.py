"""5Hz 决策与异步 M3 动作；会话独占桥接控制锁，停止后必须等动作退出。"""
from src.common.async_event_log import AsyncEventLog
from collections import deque
from contextlib import contextmanager
import logging
import math
import threading
import time

from src.combat.cast import CastController, release_latency
from src.combat.approach import cast_reposition_x
from src.combat.grounding import GroundMonitor
from src.combat.models import CombatStats
from src.combat.return_metrics import ReturnMeter
from src.combat.targeting import attack_targets, live_mobs, finite_position
from src.input.humanize import HoldSampler
from src.recovery.supervisor import RecoverySupervisor

from src.combat.control.actions import ActionMixin
from src.combat.control.recovery import RecoveryMixin
from src.combat.control.route import RouteMixin
from src.combat.control.session import SessionMixin
from src.combat.control.sweep import SweepMixin

log = logging.getLogger(__name__)
RECOVERY_CHECK_TICK_S = .05   # 脱困核验期间的决策间隔（平时 combat.fps=5 → 0.2s）


def attributed_death(now, last_cast):
    return last_cast is not None and 0 <= now - last_cast <= 3.5


class MotionCancellation:
    """外部急停与单动作中断分开，攻击抢占永不清除外部急停。"""
    def __init__(self, external, internal):
        self.external, self.internal = external, internal

    def is_set(self):
        return self.external.is_set() or self.internal.is_set()


class CombatLoop(SessionMixin, ActionMixin, RecoveryMixin, RouteMixin, SweepMixin, threading.Thread):
    """战斗循环：状态初始化与 5Hz tick 调度；会话、动作、脱困、路线与扫荡逻辑见 src/combat/control/。"""
    def __init__(self, core, map_doc):
        super().__init__(name='CombatLoop', daemon=True)
        self.core, self.cfg, self.map_doc = core, core.cfg, map_doc
        fps = float(self.cfg['combat']['fps'])
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('combat.fps 必须为有限正数')
        self.period = 1/fps
        self._halt = threading.Event()
        self._wake = threading.Event()
        self._perception_changes = 0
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
        # 11-15 ESP32 卡键跌落：游戏吞了方向键松开，程序没按键人物却一直走；补按一下重新同步
        from src.input.phantom_key import PhantomKeyGuard
        self._phantom = (PhantomKeyGuard(core.driver)
                         if self.cfg['motion'].get('phantom_resync', 1) and hasattr(core.driver, 'tap') else None)
        self.stats = CombatStats()
        self._visited_platforms = set()
        self._visited_points = set()
        self._last_cast_time = None
        self.mode = self.strategy = 'sweep'
        self.sweep = None
        self._start_generation = 0
        self._latest_start_request = -1
        self._cancelled_through = -1
        self._sweep_attributed_kills = 0
        self._sweep_start_pose = {}
        self._edge_guard = None
        self._patrol_last_on = None
        self._edge_falls = {}
        self._sweep_kind = None
        self._sweep_hold_until = self._sweep_no_stop_until = None
        self._sweep_failures = 0
        self._sweep_counts = {'walking_casts': 0, 'stationary_casts': 0, 'stop_casts': 0}
        self._action_outcomes = {}
        self._sweep_still = self._sweep_jump_at = None
        self._sweep_ungrounded_since = None
        self._action_chain = False
        self.routes_dir = None
        self._custom_route = None
        self._single = None               # 单平台状态机（定点开 / 关，MOB_CHASE §4.0）；其他模式为None
        self._anchor = None               # 定点开时同 _single，供脱困回定点等原定点逻辑使用
        self._flower = None               # 吃花计时（MOB_CHASE §4.9）；未开时为None
        self._multi_flower = None         # 双平台吃花配置：{'platform_id', 'x', 'tolerance_px', 'opts'}
        self._multi_chase_session = None  # 双平台同层追怪会话
        self._multi_clear_since = None
        self._multi_clear_need_s = 1.05
        self._buff_reader = None
        self._buff_read_at = None
        self._chase_zone = None           # 总览标注的追怪范围（世界坐标），见 _chase_zone_view
        self._step_drop = None            # 掉到合并小台阶的 (平台, 时刻)，见 _merged_step_watch
        self._dead_tracks = {}            # 单平台：本拍确认死亡的怪轨迹 → 时刻，见 _anchor_tick
        self._hurt = {}                   # 残怪：技能按着时在攻击框里的活怪或非满血怪 → 最近一次确认时刻
        self._hurt_out_since = {}         # 框外同层残怪离开攻击框的时间戳（供 hurt_step_in 判定）
        self._hurt_step_at = -1e9         # 上次派发框内靠步补刀的时间戳
        self._hurt_step_targets = frozenset()
        self._hurt_skip_log_at = -1e9
        self._hurt_skip_last_reason = ''
        unhit_cfg = self.cfg['sweep'].get('max_unhittable_s', (5.5, 6.4, 7.5))
        self._unhittable_sampler = (HoldSampler({'unhit': tuple(float(v) * 1000.0 for v in unhit_cfg)}, 0.5)
                                    if isinstance(unhit_cfg, (list, tuple)) and len(unhit_cfg) == 3 else None)
        mc_cfg = self.cfg['sweep'].get('multi_clear_idle_s', (0.8, 1.05, 1.45))
        self._multi_clear_sampler = (HoldSampler({'multi_clear': tuple(float(v) * 1000.0 for v in mc_cfg)}, 0.5)
                                     if isinstance(mc_cfg, (list, tuple)) and len(mc_cfg) == 3 else None)
        self._hold_progress_at = None
        self._hold_unhittable_limit_s = float(self.cfg['sweep'].get('max_stop_s', 6.5))
        self._hold_kills = 0
        self._hold_hp_drop_seen = False
        self._hold_min_hp = {}
        self._hold_mob_start_x = {}
        self._hold_seen_ids = set()
        self._facing_turn_at = -1e9
        self._pending_push_facing = None
        self._vanish_candidates = {}
        self._recent_kill_spots = deque(maxlen=32)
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
        from src.combat.sweep.motion import CoastModel
        # 滑行模型跨会话保留：初值由客户端地面阻力与延迟推导，停稳复核只在线修正延迟部分的偏差。
        self._sweep_coast = CoastModel(self._initial_coast_px())
        self._status_now = None
        self.running = False
        self.paused = None                # 暂停原因：会话保留、不派发动作、不按键
        self._paused_at = None
        self.state, self.stop_reason = 'stopped', ''
        self.worker = None
        self._result = self._owner = None
        self._action_clear = None         # 本次脱困动作的途中清怪；其用时不计入动作超时
        self._owns_control = False
        self._cancel_reason = ''
        self.events = deque(maxlen=int(self.cfg['combat']['event_buffer']))
        self._log_path = None
        self._event_log = AsyncEventLog()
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
        self._heartbeat_at = None
        self._return_meter = ReturnMeter()   # 定点掉台回位度量（只记录，不参与决策）
        self._session_lie_detectors = 0
        self._session_recoveries = 0
        self._session_recovery_episodes = set()
        from src.combat.human_rhythm import HumanRhythm
        self._rhythm = HumanRhythm(self.cfg['combat'].get('human_rhythm'), now=time.perf_counter())

    def wave_left_s(self, now: float | None = None) -> float | None:
        """当前单平台刷怪离下一轮刷新还有多少秒（只读，供平时鼠标避开即将刷怪的瞬间）。"""
        single = getattr(self, '_single', None)
        if not self.running or self.paused or single is None:
            return None
        waves = getattr(single, 'waves', None)
        if waves is None:
            return None
        t = time.perf_counter() if now is None else float(now)
        return waves.time_to_next(t)

    def long_break_state(self) -> dict | None:
        """当前是否正处于长休息（只读，供平时鼠标按概率顺手做一次小动作）。"""
        if not self.running or self.paused:
            return None
        rhythm = getattr(self, '_rhythm', None)
        state = rhythm.break_state if rhythm is not None else None
        return state if (state is not None and state.get('tier') == 'long') else None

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

    def _record(self, event):
        if event.get('kind') == 'recovery_started':
            episodes = getattr(self, '_session_recovery_episodes', None)
            episode = event.get('episode')
            if episodes is not None and episode is not None:
                if episode not in episodes:
                    episodes.add(episode)
                    self._session_recoveries = getattr(self, '_session_recoveries', 0) + 1
            elif hasattr(self, '_session_recoveries'):
                self._session_recoveries += 1
        self.events.append(event)
        with self._measure_tick('event_emit'):
            self.core.emit({'type': 'combat', **event})
        if self._log_path:
            with self._measure_tick('event_log_enqueue'):
                self._event_log.submit(self._log_path, event)
        meter = getattr(self, '_return_meter', None)
        if meter is not None and event.get('kind') != 'return_episode':
            meter.observe_event(event)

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

    def _heartbeat(self, perception, navigation, now):
        """每秒一条轻量心跳：长空档、连续失败事后可还原当时状态，不必保存画面。"""
        interval = float(self.cfg['combat'].get('heartbeat_s', 1.0))
        if interval <= 0 or (self._heartbeat_at is not None and now-self._heartbeat_at < interval):
            return
        self._heartbeat_at = now
        mobs = live_mobs(perception)
        me = perception.get('self') if isinstance(perception.get('self'), dict) else {}
        nav = (navigation or {}).get('pose') or {}
        held_since = getattr(self.caster, '_held_since', None)
        self._record({'timestamp': now, 'kind': 'heartbeat',
            'anchor': self._single.state if self._single is not None else None,
            'platform': nav.get('platform'), 'x': nav.get('x'),
            'visual': nav.get('visual'),                      # 11-18：定位是不是镜头坐标
            'minimap_x': None if nav.get('minimap_x') is None else round(nav['minimap_x'], 1),
            'self': {k: me.get(k) for k in ('identity', 'position', 'reason')},
            'grounded': perception.get('pose', {}).get('grounded'),
            'mobs': len(mobs), 'in_range': sum(1 for m in mobs if m.get('in_range')),
            'hurt': len(self._hurt),
            'hp_bars_visible': sum(1 for m in mobs if m.get('hp_ratio') is not None),
            'holding': self.caster.holding,
            'held_s': round(now - held_since, 2) if self.caster.holding and held_since is not None else None,
            'flower': self._flower.state if self._flower is not None else None,
            'rhythm_scale': round(self._rhythm.scale, 3) if getattr(self, '_rhythm', None) is not None else 1.0,
            'keys': sorted(self.core.driver.active),
            'owner': self._owner if self.worker else None,
            'action': self._action_kind if self.worker else None,
            'move_stall_s': round(now-self._move_progress, 2) if self.worker else None,
            'recovery': getattr(self.recovery, 'state', None)})

    def _return_tick(self, navigation, now):
        """定点模式：掉台到回位的时间构成（跌落回位重做 阶段 0 度量）。"""
        if self._anchor is None:
            return
        nav = (navigation or {}).get('pose') or {}
        if self.worker is not None:
            activity = getattr(getattr(self.core, 'motion', None), 'activity', None)
            label = (activity.current() if activity is not None else None) or f'{self._owner}:{self._action_kind}'
        elif self.recovery.state == 'active':
            label = f"recovery_{getattr(self.recovery, '_phase', None) or 'idle'}"
        else:
            label = 'combat'
        platform = nav.get('platform')
        if platform in self._anchor.plan.platform_ids:
            platform = self._anchor.plan.platform_id     # 合并的小台阶不算掉台（MOB_CHASE §4.10）
        event = self._return_meter.update(
            now, anchor_platform=self._anchor.plan.point.platform_id, platform=platform,
            x=nav.get('x'), keys=bool(self.core.driver.active), label=label, plan=self._return_plan)
        if event is not None:
            self._record(event)

    def _return_plan(self, platform, x):
        motion = getattr(self.core, 'motion', None)
        if getattr(motion, 'graph', None) is None or self._anchor is None:
            return None
        from src.topology.planner import find_path
        plan = find_path(motion.graph, int(platform), float(x), self._anchor.plan.point.platform_id,
                         motion.walk_speed, goal_x=float(self._anchor.anchor_x))
        return None if plan is None else plan.total_time

    # ---- 指定路线掉落回归（规格§4.6） ----

    # ---- 单平台定点（M8_ANCHOR_PATROL_SPEC §2） ----

    def tick(self, now=None):
        """一拍决策：门控 → 观测 → 统一脱困 → 路线监视 → 施法维持与击杀统计 → 扫荡调度。

        各阶段的先后顺序是行为的一部分（例如先登记移动进展再判无进展、脱困接管时本拍到此为止），
        拆成方法只为可读，不能调换。``checkpoint`` 的阶段名写入 tick_overrun 诊断，保持不变。
        """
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
            self._tick_gate(now)
            checkpoint('gate_and_worker')
            if not self.running or self.paused:
                self._release_cast('stopped_or_paused', now)
                return
            profile = ({'thread_id': threading.get_ident(), 'phase': 'perception_and_health',
                        'sections': {}} if profile_enabled else None)
            self._tick_profile = profile
            try:
                perception, frame_fresh, valid, navigation = self._tick_observe(now)
                self._phantom_tick(now)
                self._return_tick(navigation, now)
                checkpoint('perception_and_health')
                if not self._tick_recovery(perception, frame_fresh, navigation, now):
                    return
                if not self._tick_route_guard(valid, navigation, now):
                    return
                if profile is not None:
                    profile['phase'] = 'ground_and_kills'
                perception = self._tick_upkeep(perception, now)
                checkpoint('ground_and_kills')
                if profile is not None:
                    profile['phase'] = 'sweep_dispatch_and_events'
                self._sweep_tick(perception, now)
                checkpoint('sweep_dispatch_and_events')
            except Exception as exc:
                log.exception('战斗循环异常，停止控制')
                self.stop_session(f'combat_error: {exc}')
            finally:
                checkpoint('tail')
                self._finish_tick_timing(now, started, cpu_started, profile, phases)

    def _phantom_tick(self, now):
        """程序没按左右键、人物却在平台上平稳朝一边走：游戏卡住了那个方向键，补按一下。"""
        guard = getattr(self, '_phantom', None)
        if guard is None or not self._get_pose:
            return
        pose = self._get_pose()
        if pose is None or not pose.ok:
            guard.reset()
            return
        key = guard.drift(now, pose.x, pose.platform_id, pose.rope_id, getattr(pose, 'raw_y', None))
        if key is None:
            return
        guard.resync(key, now, f'没按方向键，人物在 P{pose.platform_id} 自己往{"左" if key == "left" else "右"}走')
        self._record({'timestamp': now, 'kind': 'phantom_key_resync', 'key': key, 'reason': 'drift',
                      'platform_id': pose.platform_id, 'x': round(pose.x, 1)})

    def _tick_gate(self, now):
        """急停/失焦门控，并回收已结束的动作线程。"""
        self._tick_thread = threading.get_ident()
        if self.running:
            self._status_now = now
            self._check_gate(now)
        self._poll_worker(now)

    def _tick_observe(self, now):
        """读本拍感知；返回 (感知, 帧新鲜, 调度可用, 可信导航视图)。"""
        perception = self.core.perception_status()
        timestamp = perception.get('timestamp')
        # 脱困的 frame_stale 只看快照本身；定位是否可用另由 nav_pose 表达（06B §3.2、§4）
        frame_fresh = self._frame_fresh(perception, now)
        # 调度有效性另外还要求定位可用；人物识别结果不再是停止条件（06B §9.3）
        valid = (frame_fresh and perception.get('pose', {}).get('ok')
                 and finite_position((perception['pose'].get('x'), perception['pose'].get('feet_y'))))
        # 每拍都构造可信小地图导航视图：它是脱困 nav_pose 的唯一来源（06B §9.9）
        navigation = self._patrol_navigation_view(now, perception)
        if not valid or self._custom_route:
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
        return perception, frame_fresh, valid, navigation

    def _tick_recovery(self, perception, frame_fresh, navigation, now):
        """统一脱困观察与接管；返回本拍是否继续常规调度。"""
        # 统一脱困：旧的 A/B 类停止入口已换成线索，这里统一观察；接管时独占本拍（06B §9.3）
        # 先用本拍新鲜定位登记移动进展，再判无进展：否则刚走出去的一步会被当成卡住
        self._note_motion_progress(now)
        # An earlier pose/rope/navigation problem must not hide a later
        # fall. Active recovery returns below before the ordinary patrol
        # watcher; merge off_route into that same episode once grounded.
        if (self.recovery.state == 'active' and self._custom_route
                and 'off_route' not in self.recovery.status().clues):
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
            reason = 'character_immobile_alert' if getattr(self.recovery, 'immobile_alert', False) else 'recovery_failed'
            self.stop_session(reason)
            return False
        if self.recovery.state == 'active':
            self._recovery_tick(now)
            return False
        self._recovery_taken = False
        return True

    def _tick_route_guard(self, valid, navigation, now):
        """指定路线的偏离监视，以及无效帧时的保守处理；返回本拍是否继续。"""
        # 血量由游戏宠物补给，战斗循环不读取或判断 HP。
        if self._custom_route:
            if navigation is not None:
                self._patrol_watch(navigation, now)
            else:
                self._patrol_off_since = None
            if not self.running:
                return False
        if not valid:
            # 短暂感知失效先遵守 attack_min（60~130ms）最短按住保护，防刚按攻击键 1~14ms 就瞬松；
            # 急停/失焦/测谎等由 _tick_gate 立即强松，不经过这里。
            wait_min = getattr(self.caster, 'should_wait_min_hold', None)
            if not (self.caster.holding and wait_min is not None and wait_min(now)):
                self._release_cast('perception_invalid', now)
            # M4 玩家识别短时失效不取消已由 M3 小地图定位监控的移动。
            if self.worker and now-self._action_started >= self._action_timeout:
                self._cancel_action('action_timeout')
            return False
        return True

    def _tick_upkeep(self, perception, now):
        """落地标记、按住攻击维持与击杀统计；返回带 grounded 标记的感知。"""
        if self._get_pose:
            grounded = self._tick_grounded if self._tick_grounded is not None else self._grounded()
            perception = dict(perception, pose=dict(perception['pose'], grounded=grounded))
        # 12-04 与 _sweep_tick 共用同一份 sweep_cast_view：仅在按住攻击时重算，防止边缘怪在 maintain 判不在框松键、0.5ms 后又重按
        if self.sweep is not None and self.caster.holding:
            from src.combat.sweep.skills import sweep_cast_view
            held = {'left', 'right'} & self.core.driver.active
            moving = self._sweep_walking(perception)
            direction = next(iter(held)) if moving and len(held) == 1 else None
            perception = sweep_cast_view(perception, self.cfg, direction, holding=True)
        held_since = self.caster.last_cast_time if self.caster.holding else None
        self.caster.maintain(
            perception,
            allowed=(
                not bool({'jump', 'up', 'down'} & self.core.driver.active)
                and (self.worker is None or self._action_kind == 'walk')
                and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None)
            ),
        )
        if self.caster.holding:
            if self._hold_progress_at is None:
                self._hold_progress_at = now
                self._hold_unhittable_limit_s = (
                    self._unhittable_sampler.seconds('unhit', float(self.cfg['sweep'].get('max_stop_s', 6.5)))
                    if self._unhittable_sampler is not None else float(self.cfg['sweep'].get('max_stop_s', 6.5)))
                self._hold_kills = 0
                self._hold_hp_drop_seen = False
                self._hold_min_hp = {}
                self._hold_mob_start_x = {}
                self._hold_seen_ids = set()
            # 技能按着时框里的活怪算挨过打；同时跟踪新目标进框、血条下降与受击推拉位移（>=10px），重置卡怪/打空计时
            for m in perception.get('mobs', []):
                tid = m.get('track_id')
                if (m.get('in_range') and m.get('fresh') and isinstance(tid, int)
                        and not str(m.get('action', '')).startswith('die')):
                    self._hurt[tid] = now
                    if tid not in self._hold_seen_ids:
                        self._hold_seen_ids.add(tid)
                        self._hold_progress_at = now
                    w = m.get('world')
                    if isinstance(w, (list, tuple)) and len(w) >= 1 and isinstance(w[0], (int, float)) and math.isfinite(float(w[0])):
                        wx = float(w[0])
                        sx = self._hold_mob_start_x.get(tid)
                        if sx is None:
                            self._hold_mob_start_x[tid] = wx
                        elif abs(wx - sx) >= 10.0:
                            # 冰咆哮每命中一发平移 ~21px：只要目标出现 >=10px 真实位移即证实有效命中，不再误判打空
                            self._hold_mob_start_x[tid] = wx
                            self._hold_progress_at = now
                    hp = m.get('hp_ratio')
                    if isinstance(hp, (int, float)) and 0.0 <= float(hp) <= 1.0:
                        fhp = float(hp)
                        prev_min = self._hold_min_hp.get(tid)
                        if prev_min is None:
                            self._hold_min_hp[tid] = fhp
                        elif fhp <= prev_min - 0.03:
                            self._hold_min_hp[tid] = fhp
                            self._hold_hp_drop_seen = True
                            self._hold_progress_at = now
        pose_y = (perception.get('pose') or {}).get('feet_y')
        if isinstance(pose_y, (int, float)) and math.isfinite(float(pose_y)):
            for m in live_mobs(perception):
                hp = m.get('hp_ratio')
                if (isinstance(hp, (int, float)) and 0.0 < float(hp) < 0.98
                        and abs(float(m['world'][1]) - float(pose_y)) <= 50.):
                    self._hurt.setdefault(m['track_id'], now)
        if held_since is not None and not self.caster.holding:
            self._record_cast_release(held_since, now, perception)
        # 此父区间包含事件输出子区间；诊断时不能把两层耗时直接相加。
        with self._measure_tick('kill_observation'):
            self._observe_kills(perception, now)
        return perception

    def _record_cast_release(self, held_since, now, perception=None):
        """统一记录 cast_release 事件并重置本轮按住统计，避免打断/停机路径漏记。"""
        rem_live = (
            sum(1 for m in attack_targets(perception, self.cfg) if m.get('in_range'))
            if perception is not None else None
        )
        release_delay_s = release_latency(perception, now) if perception is not None else None
        self._record({
            'timestamp': now,
            'kind': 'cast_release',
            'held_s': round(max(0.0, now - held_since), 3),
            'reason': getattr(self.caster, 'last_release_reason', None),
            'release_delay_s': release_delay_s,
            'kills_in_hold': self._hold_kills,
            'hp_drop_seen': self._hold_hp_drop_seen,
            'remaining_in_range': rem_live,
        })
        self._hold_progress_at = None
        self._hold_kills = 0
        self._hold_hp_drop_seen = False
        self._hold_min_hp.clear()
        self._hold_mob_start_x.clear()
        self._hold_seen_ids.clear()

    def _release_cast(self, reason: str, now: float | None = None, perception=None):
        """松开按住的技能键并在确实发生松键时补记 cast_release。"""
        held_since = self.caster.last_cast_time if self.caster.holding else None
        self.caster.release(reason)
        if held_since is not None and not self.caster.holding:
            self._record_cast_release(
                held_since,
                time.perf_counter() if now is None else now,
                perception,
            )

    def _observe_kills(self, perception, now):
        """只读击杀统计（不影响任何按键/施法决策）：视觉死亡确认 + 框内挨打后视野内原地消失兜底归因。"""
        mobs_all = perception.get('mobs', [])
        attacking = self.caster.holding or attributed_death(now, self.caster.last_cast_time)
        for m in mobs_all:
            tid = m.get('track_id')
            if not isinstance(tid, int):
                continue
            w = m.get('world')
            has_w = (isinstance(w, (list, tuple)) and len(w) >= 2
                     and all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in w[:2]))
            if str(m.get('action', '')).startswith('die'):
                self._vanish_candidates.pop(tid, None)
                if tid not in self._kills:
                    self._kills.add(tid)
                    self.stats.total_kills += 1
                    self._hurt.pop(tid, None)
                    if has_w:
                        self._recent_kill_spots.append((now, float(w[0]), float(w[1])))
                    if self.caster.holding:
                        self._hold_kills += 1
                        self._hold_progress_at = now
                    if self._single:
                        self._single.note_kill()
                    if attacking:
                        self._sweep_attributed_kills += 1
                    self._record({'timestamp': now, 'kind': 'estimated_kill', 'track_id': tid,
                                  'mob_id': m.get('mob_id'), 'killed_by_hp': bool(m.get('killed_by_hp'))})
                continue
            if tid in self._kills:
                continue
            cand = self._vanish_candidates.get(tid)
            if attacking and m.get('in_range') and m.get('fresh') and has_w:
                if cand is None:
                    self._vanish_candidates[tid] = {
                        'mob_id': m.get('mob_id'), 'first_hit': now, 'last_hit': now,
                        'last_seen': now, 'x': float(w[0]), 'y': float(w[1]), 'in_range_last': True}
                else:
                    cand.update(last_hit=now, last_seen=now, x=float(w[0]), y=float(w[1]), in_range_last=True)
            elif cand is not None and m.get('fresh'):
                cand['last_seen'] = now
                cand['in_range_last'] = bool(m.get('in_range'))
                if has_w:
                    cand['x'], cand['y'] = float(w[0]), float(w[1])
        if not self._vanish_candidates:
            return
        pose = perception.get('pose') or {}
        pose_ok = bool(pose.get('ok'))
        px, py = pose.get('x'), pose.get('feet_y')
        pose_finite = (pose_ok and isinstance(px, (int, float)) and isinstance(py, (int, float))
                       and math.isfinite(float(px)) and math.isfinite(float(py)))
        live = live_mobs(perception)
        for tid, cand in list(self._vanish_candidates.items()):
            if tid in self._kills:
                del self._vanish_candidates[tid]
                continue
            if now - cand['last_seen'] < 1.0:
                continue
            del self._vanish_candidates[tid]
            if not cand['in_range_last'] or cand['last_seen'] - cand['last_hit'] > 1.2:
                continue
            if not pose_finite or abs(float(px) - cand['x']) > 360. or abs(float(py) - cand['y']) > 160.:
                continue
            if any(abs(float(lm['world'][0]) - cand['x']) <= 55. and abs(float(lm['world'][1]) - cand['y']) <= 45.
                   for lm in live):
                continue
            if any(now - kt <= 1.8 and abs(kx - cand['x']) <= 55. and abs(ky - cand['y']) <= 45.
                   for kt, kx, ky in self._recent_kill_spots):
                continue
            self._kills.add(tid)
            self.stats.total_kills += 1
            self._hurt.pop(tid, None)
            self._recent_kill_spots.append((now, cand['x'], cand['y']))
            if self.caster.holding:
                self._hold_kills += 1
                self._hold_progress_at = now
            if self._single:
                self._single.note_kill()
            self._sweep_attributed_kills += 1
            self._record({'timestamp': now, 'kind': 'estimated_kill', 'track_id': tid,
                          'mob_id': cand['mob_id'], 'killed_by_hp': False, 'killed_by_vanish': True})

    def _finish_tick_timing(self, now, started, cpu_started, profile, phases):
        """记录本拍耗时；超出决策周期时写 tick_overrun 证据。"""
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

    def wake(self):
        """感知线程通知：技能框内活怪有变化（新怪进框 / 全部离开）。立刻再跑一拍，不等 5 次/秒的下一拍。"""
        self._perception_changes += 1
        self._wake.set()

    def run(self):
        while not self._halt.is_set():
            started = time.perf_counter()
            deadline = started+self.period
            changes = self._perception_changes
            try:
                self.tick()
            except Exception as exc:
                log.exception('战斗主循环未捕获异常，立即停止控制并释放按键')
                try:
                    self.stop_session(f'combat_error: {exc}', emergency=True)
                except Exception:
                    log.exception('异常停机收尾失败')
                try:
                    self.core.driver.release_all()
                except Exception:
                    log.exception('异常释放按键失败')
            # Clear before reading the latest keydown: a later worker callback
            # then wakes wait(), including skills faster than the base tick.
            self._wake.clear()
            if self._perception_changes != changes:
                continue      # 本拍运行期间感知又有变化：clear 会吞掉那次唤醒，直接再跑一拍
            with self._lock:
                if (self.running and not self.paused
                        and getattr(self.recovery, '_phase', None) in ('settle', 'check')):
                    # 脱困动作结束后的核验只要一两帧新画面（定点回位约 0.05s+0.05s），按 5 次/秒检查要多等
                    # 两拍：11-01 实测回到 P18、身边有怪，导航结束到交还战斗等了 0.47s
                    deadline = min(deadline, started+RECOVERY_CHECK_TICK_S)
                if (self.running and not self.paused and not self.caster.hold_mode
                        and self.caster.last_cast_time is not None):
                    ready_at = self.caster.last_cast_time+getattr(self.caster, '_tap_interval_s', self.caster.interval_s)
                    # Wake at the input deadline, then run all normal gates again.
                    # A deadline crossed inside tick needs one immediate recheck;
                    # an already-expired deadline must not cause a busy loop.
                    if ready_at > started:
                        deadline = min(deadline, ready_at)
                caster = getattr(self, 'caster', None)
                wake_at = (caster.next_wakeup_at() if caster is not None and hasattr(caster, 'next_wakeup_at')
                           else getattr(caster, 'reaction_ready_at', None)) if self.running and not self.paused else None
                if wake_at is not None and wake_at > started:
                    deadline = min(deadline, wake_at)     # 出手反应 / 松键反应 / 重按冷却到期即唤醒，不等 5Hz 下一拍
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

        self._event_log.close(timeout=1.)
