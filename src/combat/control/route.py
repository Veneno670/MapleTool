"""CombatLoop 的指定路线巡逻（单平台/多平台/定点）：路线准备、偏离监视与回归、边缘保护、定点状态机。"""
from pathlib import Path
import logging
import math
import time

from src.combat.approach import cast_reposition_x, rope_safe_positions
from src.combat.costs import CostModel
from src.combat.models import CombatAction
from src.combat.patrol.progress import PatrolPoint
from src.combat.sites import load_spawns
from src.combat.targeting import finite_position, live_mobs, mob_platform
from src.recovery.contract import Clue

# 与 CombatLoop 共用记录器名，控制台日志的来源显示不变。
log = logging.getLogger('src.combat.loop')


class RouteMixin:
    """指定路线巡逻（单平台/多平台/定点）：路线准备、偏离监视与回归、边缘保护、定点状态机。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def _routes_directory(self):
        if self.routes_dir is not None:
            return Path(self.routes_dir)
        map_dir = getattr(self.core, 'map_dir', None) or (
            Path(__file__).resolve().parents[2]/'data'/'maps'/str(self.cfg['bot']['map_id']))
        return Path(map_dir)/self.cfg['patrol_route']['routes_dir']

    def _topology_signature(self):
        """当前拓扑签名；地图目录不可用时返回None，路线一律按点选位置重新定位。"""
        from src.combat.patrol.route import topology_signature
        map_dir = getattr(self.core, 'map_dir', None)
        try:
            return topology_signature(map_dir, self.cfg) if map_dir else None
        except OSError:
            return None

    def _prepare_patrol_route(self, source):
        """用户指定平台的巡逻路线：替换自动规划的点序，执行仍由SweepRoute完成（规格§4.4）。"""
        from src.combat.patrol.route import (PatrolRoute, RouteError, guard_summary, load_route,
                                             resolve_route, route_from_dict)
        from src.combat.sweep.route import SweepRoute, _static_spawns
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
            from src.combat.sweep.hazards import HazardStore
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
        from src.combat.patrol.edge_guard import context_from_map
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
        from src.combat.patrol.edge_guard import platform_guard, settings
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
        from src.combat.patrol.route import guard_entry, single_platform_points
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
        from src.combat.sweep.motion import same_surface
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
