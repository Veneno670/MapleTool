"""CombatLoop 的全地图巡逻（扫荡）：路线准备、主环/塔楼推进、自适应塔楼、走着遇怪停步出手与解卡。"""
import logging
import threading
import time

from src.combat.action_result import action_cancelled
from src.combat.approach import cast_reposition_x
from src.combat.cast import cast_latency
from src.combat.costs import CostModel
from src.combat.memory import MobMemory
from src.combat.patrol.progress import PatrolPoint
from src.combat.sites import load_spawns
from src.combat.sweep.adaptive import SweepAdaptive
from src.combat.targeting import can_attack, live_mobs, mob_platform
from src.combat.view import view_rect, visible_fraction
from src.common.skills import cast_interval_s
from src.recovery.contract import Clue

# 与 CombatLoop 共用记录器名，控制台日志的来源显示不变。
log = logging.getLogger('src.combat.loop')
ANCHOR_STALL_PAUSE_S = 1.5   # 定点平台上走不动：停下这么久（照常打怪）再走
ANCHOR_STALL_LIMIT = 5       # 连续这么多次走不动才当导航失败交给脱困


class SweepMixin:
    """全地图巡逻（扫荡）：路线准备、主环/塔楼推进、自适应塔楼、走着遇怪停步出手与解卡。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def _prepare_sweep(self):
        from src.combat.sweep.cache import load_or_build_route
        graph = self.core.motion.graph
        spawns = load_spawns(self.map_doc, graph, self.cfg)
        costs = None
        if self.cfg['sweep'].get('online_costs', False):
            costs = CostModel(graph, self.cfg, self.core.runtime/'combat'/self.cfg['costs']['file'],
                              signature=str(self.map_doc.get('map_id', 'unknown')))
        route = load_or_build_route(self.map_doc, graph, self.cfg, costs,
                                   self.core.runtime/'combat'/'sweep_plans')
        return spawns, route, costs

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
            from src.combat.sweep.cache import load_or_build_route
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
            from src.combat.sweep.learning import record_sweep_result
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
                self._anchor_stalls = 0
            elif self._anchor_walk_stalled(result, now):
                pass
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

    def _anchor_walk_stalled(self, result, now):
        """定点平台上走回定点时按住方向不动：先停下打怪、过一会儿再走，不当导航失败。

        11-01 定点长跑 12.7h 里 4 次被怪推开后走不动（小地图确认按着方向 4s 没动），连续 3 次
        判为导航失败进入脱困：人本来就在定点平台上，脱困期间不打怪，每次耽误 10–14s。
        连续 ANCHOR_STALL_LIMIT 次都走不动才交给原来的导航失败处理。"""
        if (self._anchor is None or self._sweep_kind != 'walk' or '不动' not in str(result.get('reason', ''))
                or self._action_platform != self._anchor.plan.point.platform_id):
            return False
        self._anchor_stalls = getattr(self, '_anchor_stalls', 0) + 1
        if self._anchor_stalls > ANCHOR_STALL_LIMIT:
            return False     # 一直走不动：之后每次都按导航失败计数，直到有一次走到（成功时清零）
        self._anchor_walk_retry_at = now + ANCHOR_STALL_PAUSE_S
        self._record({'timestamp': now, 'kind': 'anchor_walk_stalled', 'stalls': self._anchor_stalls,
                      'reason': result.get('reason', ''), 'x': self._action_x})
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
                      'action_kind': self._action_kind if self.worker else None,
                      **{k: result[k] for k in ('react_tier', 'react_delay_s') if k in result},
                      **cast_latency(perception, result['cast_time'], result['track_ids'],
                                     max((t for t in (getattr(self.caster, 'released_at', None),
                                                      getattr(self, '_cast_allowed_since', None))
                                          if t is not None), default=None))})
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
        if self.caster.holding:
            self._sweep_still = (now, pose.x)    # 走着出手刚按下技能、方向键还没松（正常几毫秒内就松）：不算卡住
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
        """人物是否正在地面上走：普通 walk，或下降边 / 下降链在源平台、中间台上的地面段（走着遇怪可停步出手）。"""
        if not self.worker or self._owner not in ('sweep', 'anchor_chase', 'flower'):
            return False
        if self._action_kind == 'walk':
            return True
        pose = perception.get('pose', {})
        ground = getattr(self, '_action_ground', None) or {self._sweep_start_pose.get('platform')}
        return (self._action_kind == 'navigate' and getattr(self, '_action_edge_id', None) is not None
                and isinstance(pose.get('platform'), int) and pose.get('rope') is None
                and pose['platform'] in ground)

    def _stop_for_cast(self, now):
        """行走中遇怪要不要停下出手：扫荡、回站点、吃花、下降链途中都停（11-08 用户：不清掉身边的怪
        就容易被撞飞）。只有停下后按住技能超过 max_stop_s 仍没打完，才在随后 max_stop_s 内先走不停。"""
        if self._owner == 'flower' and getattr(self, '_flower_urgent', False):
            return False                 # 快放花赶回吃花位：途中不停下打怪（11-18 用户）
        return (not self._action_cancel.is_set()
                and (self._sweep_no_stop_until is None or now >= self._sweep_no_stop_until))

    def _route_direction(self, pose):
        """路线优先的几种移动里，人物前进的方向（+1 右 / -1 左）；其余情况（扫荡巡逻、追怪、站点上）返回 None。"""
        x = pose.get('x')
        if x is None:
            return None
        single = getattr(self, '_single', None)
        goal = None
        if single is not None and single.state == 'recenter':
            goal = single.anchor_x
        elif single is not None and single.state == 'flower' and single.flower_point is not None:
            if single.flower_arrived and not (self.worker is not None and self._owner == 'flower'):
                return None          # 已在吃花位等花、没在走：框里的怪不分前后都打（11-18：原来偏开 10px 就不打身后的怪）
            goal = single.flower_point.x
        elif self.worker is not None and self._owner == 'sweep' and self._action_kind == 'navigate':
            held = {'left', 'right'} & self.core.driver.active
            if len(held) == 1:
                return -1 if 'left' in held else 1
            goal = getattr(self, '_action_x', None)
        if goal is None or abs(goal-x) <= self.cfg['motion']['walk_tolerance']:
            return None
        return 1 if goal > x else -1

    def _may_move_while_attacking(self, now):
        """技能按着（技能框里还有怪）时不派发移动；按住超过 max_stop_s 才走（怪一直打不死时别原地站死），
        并在随后 max_stop_s 内行走不再为出手停步。派发时 _submit 会先松开技能键，驱动再等施法后摇做完才按方向键。"""
        since = getattr(self.caster, '_held_since', None)
        if since is None or now-since < self.cfg['sweep']['max_stop_s']:
            return False
        self._sweep_no_stop_until = now+self.cfg['sweep']['max_stop_s']
        return True

    def _sweep_tick(self, perception, now):
        """蛇形扫荡：范围外怪只记录不追；平地行走中直接施法，不取消移动、不设额度。"""
        self._sweep_observe(perception, now)
        # 按 combat.skill 重算技能框（11-18 删了 skill_generalization 对照开关）
        from src.combat.sweep.skills import sweep_cast_view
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
        # 11-08 用户：下降链、吃花、回站点途中只打路线前方的怪，身后的不打，路线优先。
        targets = in_range
        route_dir = self._route_direction(pose)
        if route_dir is not None:
            from src.combat.recovery_clear import on_path
            targets = on_path(in_range, pose['x'], route_dir, float(self.cfg['combat'].get('path_behind_px', 10)))
            if self.caster.holding and not targets:
                self.caster.release('only_behind')        # 前方的怪打完了，只剩身后的：松开技能接着走
        if pose.get('grounded') is True or self._sweep_ungrounded_since is None:
            self._sweep_ungrounded_since = now
        # 新进框的怪：等一个人的反应时间再出手（也不提前停步/取消行走，看到怪到动手之间人照常走，11-28）
        reacting = getattr(self.caster, 'reaction_wait', None)
        castable = (targets and self.caster.ready(now) and not vertical
                    and (reacting is None or reacting(perception) is None)
                    and isinstance(pose.get('platform'), int) and pose.get('rope') is None
                    and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None))
        grounded = pose.get('grounded') is True and can_attack(perception)
        # 11-08 用户要求按手动习惯：移动和攻击不长时间同时按住。
        # 走着遇怪（cast_while_walking）：立刻按住技能键，同时取消行走，方向键随即松开（walk_cast_release_ms 默认 0），
        # 技能键一直按着，直到技能框里没怪；之后等施法后摇做完再走。关掉则先停稳再出手。
        dead = getattr(self, '_dead_tracks', {})     # 本拍识别层确认死亡的怪：不为它停步
        walk_cast = (castable and grounded and self.cfg['combat'].get('cast_while_walking', True)
                     and walking and any(m.get('track_id') not in dead for m in targets)
                     and bool({'left', 'right'} & self.core.driver.active)   # 点按间隙方向键没按着：走下面的先停再打
                     and self._stop_for_cast(now))
        if castable and self.worker is None:
            if grounded:
                mode = 'stop' if self._sweep_hold_until is not None else 'stationary'
                if self._sweep_cast(perception, now, mode):
                    self._sweep_hold_until = None
        elif walk_cast:
            # 先按技能、再取消行走：行走线程收尾立刻松方向键（用户 11-08：按下技能的一瞬间松开最好）。
            # 方向键已确认按着，全速行走段不会再补按，不会撞上点按。
            if self._sweep_cast(perception, now, 'walking') and self._owner != 'anchor_chase':
                self._sweep_hold_until = now+cfg['max_stop_s']   # 打完这框怪再派下一段
            self._cancel_action('chase_engage' if self._owner == 'anchor_chase' else 'sweep_attack')
        elif (castable and walking and self._owner != 'anchor_chase'   # 追怪由「追到怪物，停步出手」处理
              and self._stop_for_cast(now) and (grounded or not self._action_chain)
              and (grounded or now-self._sweep_ungrounded_since >= (cfg.get('stop_grace_s', 0.) if self.sweep.flow else 0.))):
            # 行走途中前方的怪进了技能框：先停下（松方向键），下一拍站着出手；打完再走（11-09 默认，全程一个键）。
            # 还没确认落地（斜坡）时同样先停，确认落地后再打；刚落地落地确认约300ms，宽限内先不停。
            # 下降链在空中/落地确认中不停（中途松方向键会改变落点），落到中间台站稳后才停下来打。
            self._sweep_hold_until = now+cfg['max_stop_s']
            self._record({'timestamp': now, 'kind': 'sweep_stop_for_cast', 'platform_id': pose.get('platform')})
            self._cancel_action('sweep_stop_cast')
        if self._sweep_hold_until is not None and (now >= self._sweep_hold_until or not targets):
            if now >= self._sweep_hold_until:
                self._sweep_no_stop_until = now+cfg['max_stop_s']
            self._sweep_hold_until = None
        moves = self._anchor_tick(perception, now, in_range) if self._single else True
        if moves and now < getattr(self, '_anchor_walk_retry_at', 0.):
            moves = False      # 刚在定点平台上走不动：先站着打怪，稍后再走
        if moves and time.perf_counter() < getattr(self, '_walk_retry_at', 0.):
            moves = False      # 走路一步没走就失败（被撞飞、定位暂时没平台）：稍后再派，免得空转（11-25 19:40:13 空转 824 次）
        if moves and self.caster.holding and not self._may_move_while_attacking(now):
            moves = False      # 按手动习惯：技能按着时不起步，打完（技能框里没怪、松开技能）再走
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
