"""CombatLoop 的指定路线巡逻（单平台定点开 / 关、多平台）：路线准备、偏离监视与回归、边缘保护、单平台状态机。"""
from pathlib import Path
import logging
import math
import time

from src.combat.chase import plan_chase
from src.combat.costs import CostModel
from src.combat.models import CombatAction
from src.combat.patrol.progress import PatrolPoint
from src.combat.sites import load_spawns
from src.combat.targeting import finite_position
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
        from src.combat.patrol.route import PatrolRoute, guard_summary, load_route, resolve_route, route_from_dict
        from src.combat.patrol.platform_plan import RouteError
        from src.combat.sweep.route import SweepRoute
        from src.combat.sweep.plan import _static_spawns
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
        single = resolved.single
        # 定点开时只有定点一个路线点（单点守点）；定点关时为两端点往返。追击、吃花的行走另行派发。
        sweep = SweepRoute([single.point] if single and single.anchor else resolved.points, graph, self.cfg,
                           transition, _static_spawns(spawns, set(resolved.platform_ids), graph, self.cfg),
                           tower=())
        sweep.precise_arrival = route.patrol_mode in ('single', 'anchor')
        sweep.single_plan = single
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
        if single:
            sweep.patrol_route['single'] = single.summary()
            # 合并的小台阶算在路线内：掉到这里不提交 off_route，不进脱困，Bark 不发跌落（MOB_CHASE §4.10）
            sweep.patrol_route['merged_platforms'] = [s.platform_id for s in single.merged_steps]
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
        from src.combat.patrol.route import guard_entry
        from src.combat.patrol.platform_plan import single_platform_points
        route = self._custom_route
        index = route['platforms'].index(pid)
        x_range = route['x_ranges'][index] if route.get('x_ranges') else None
        points = single_platform_points(self.core.motion.graph, pid, self.cfg, x_range,
                                        (guard.left.inset, guard.right.inset),
                                        spawn_xs=self._edge_guard.spawn_xs.get(pid, []) if self._edge_guard else [],
                                        short_walk=route.get('patrol_mode') == 'single',
                                        avoid_rope=route.get('patrol_mode') != 'single')
        if self._anchor:
            # 定点开时端点不叠加防击落内缩（PATROL_BOUNDARIES），只更新显示。
            for entry in route.get('edge_guard', []):
                if entry['platform_id'] == pid:
                    entry.update(guard_entry(pid, guard))
            return
        mine = [i for i, p in enumerate(self.sweep.main) if p.platform_id == pid]
        if len(points) != 2 or len(mine) != 2:
            return
        if self._single:
            plan = self._single.plan
            flower_point = self._single.flower_point
            if plan.flower and flower_point is not None:
                from src.combat.patrol.platform_plan import flower_clamp
                points = flower_clamp(points, flower_point.x, plan.flower['lead_s'], self.cfg['physics']['walk_speed'])
            plan.endpoints = list(points)      # 追击落点的边界跟着收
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
        merged = self._custom_route.get('merged_platforms') or ()
        return any(same_surface(self.core.motion.graph, rp, pid, x, match)
                   for rp in (*self._custom_route['platforms'], *merged))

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
        confidence = self.cfg['perception'].get('self_tracking', {}).get('min_dot_confidence', .6)
        valid = (pose is not None and pose.ok and mm is not None and mm.ok
                 and not mm.ambiguous and not mm.offset_from_hold and mm.confidence >= confidence
                 and all(isinstance(v, (int, float)) and math.isfinite(v)
                         for v in (pose.t, pose.raw_x, pose.raw_y, pose.x, pose.feet_y))
                 and 0 <= observed_at-pose.t <= self.cfg['motion']['pose_timeout'])
        if not valid:
            return None
        view = {'ok': True, 'x': pose.x, 'feet_y': pose.feet_y, 'raw': [pose.raw_x, pose.raw_y],
                'platform': pose.platform_id, 'rope': pose.rope_id,
                'visual': bool(getattr(pose, 'visual', False)), 'minimap_x': getattr(pose, 'minimap_x', None)}
        return {'pose': dict(view, timestamp=pose.t, grounded=self._tick_grounded)}

    def _snapshot_navigation_view(self, now, perception):
        """没有接入动作控制器（无 M3 实时定位）时，退回感知快照里同帧的小地图定位，同样的可信门槛。"""
        pose = (perception or {}).get('pose') or {}
        ts = (perception or {}).get('timestamp')
        mm = pose.get('minimap')
        confidence = self.cfg['perception'].get('self_tracking', {}).get('min_dot_confidence', .6)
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
        if self._single:
            self._single.begin_return(now)
            while self._single.events:
                self._record(self._single.events.pop(0))
        if not self._anchor:              # 掉落后回到最近的路线点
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
        now = self._status_now
        extra = {}
        if self._single and now:
            extra['single'] = self._single.status(now)
            if self._flower is not None:
                extra['single']['flower_status'] = self._flower.status(now)
            if self._anchor:
                extra['anchor'] = extra['single']
        recovery = self.recovery.status()
        returning = recovery.primary == 'off_route' and recovery.state == 'active'
        return dict(self._custom_route, off_route_count=self._patrol_off_count,
                    last_off_route=self._patrol_last_off, returning=returning,
                    return_remaining_s=(max(0., recovery.budget_s-recovery.elapsed_s)
                                        if returning else None),
                    **extra)

    def _platform_patrol_no_rope(self):
        return self._single is not None or bool(self._custom_route and
            self._custom_route.get('patrol_mode') == 'single')

    def _read_buff(self, now):
        """吃花：每 0.5s 读一次右上角状态栏；读不到画面时返回 None（沿用上次读数按时间扣减）。"""
        if self._buff_read_at is not None and now-self._buff_read_at < .5:
            return None
        self._buff_read_at = now
        image = None
        reader = getattr(self, '_buff_image', None)
        if reader is not None:
            image = reader()
        else:
            latest = getattr(getattr(self.core, 'perception', None), 'latest', None)
            packet = getattr(getattr(latest, 'observation', None), 'packet', None)
            image = getattr(packet, 'image', None)
        if image is None:
            return None
        if self._buff_reader is None:
            from src.perception.buffs import BuffReader
            self._buff_reader = BuffReader(self.cfg['patrol_route'].get('flower', {}).get('reader'))
        return self._buff_reader.read(image, now)

    def _flower_return_now(self, command):
        """快放花、要回吃花位的行走：不等框里的怪打完。"""
        return command[2] == 'flower' and getattr(self, '_flower_urgent', False)

    def _flower_tick(self, now, x, on_platform):
        flower, single = self._flower, self._single
        self._flower_urgent = False
        if flower is None or single.flower_point is None:
            return False
        reading = self._read_buff(now)
        # 到过吃花位以后，被撞开等待半径以内也算在点上等（等待计时照常累计）
        at_point = on_platform and (single.at_flower(x) or single.flower_waiting(x))
        walk_s = 0. if x is None else abs(x-single.flower_point.x)/self.cfg['physics']['walk_speed']*1.5
        travel = walk_s+2.
        due = flower.update(now, reading, at_point=at_point, travel_s=travel, x=x)
        while flower.events:
            self._record(flower.events.pop(0))
        due = due and on_platform and self.recovery.state != 'active'
        # 快放花（剩余 ≤ return_before_s + 走回去的时间；已到期或探点时剩余按 0 算）：在等待半径外就不管怪直接回
        remaining = flower.remaining if flower.remaining is not None else 0.
        self._flower_urgent = due and remaining <= float(flower.opts.get('return_before_s', 5.))+walk_s
        return due

    def _chase_zone_view(self, single, pid, x):
        """总览标注用的追怪范围（世界坐标）：怪的身体框碰到这个框、且离人不超过最远追击距离才会追。

        横向 = 能站的区间两端各加技能框（内缩 attack_range_margin_px），再与「人 ± 最远追击距离」取交；
        纵向 = 站位处平台表面 + 技能框上下沿（同样内缩）——与 plan_chase 的覆盖判断同一几何。
        """
        from src.combat.chase import max_chase_distance
        from src.common.skills import attack_bounds, selected_skill
        platform = self.core.motion.graph.platforms.get(pid)
        if platform is None or x is None:
            return None
        skill = selected_skill(self.cfg)
        inset = float(self.cfg['combat'].get('attack_range_margin_px', 0))
        boxes = [attack_bounds(skill, d, inset) for d in ('left', 'right')]
        l, t = min(b[0] for b in boxes), min(b[1] for b in boxes)
        r, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
        left, right = single.plan.chase_bounds
        ys = [y for y in (platform.surface_y_at(left), platform.surface_y_at(right), platform.surface_y_at(x))
              if y is not None]
        if not ys:
            return None
        limit = max_chase_distance(self.cfg, single.anchor_on)
        x0, x1 = max(left+l, x-limit), min(right+r, x+limit)
        if x1 <= x0:
            return None
        y0, y1 = min(ys)+t, max(ys)+bottom
        surface = platform.surface_y_at(min(max(x, left), right)) or ys[0]
        return ({'box_world': (x0, y0, x1-x0, y1-y0), 'color': (255, 200, 0), 'label': 'CHASE',
                 'line_world': ((left, surface), (right, surface))},)

    def _merged_step_watch(self, on_step, pid, x, now):
        """掉到合并的小台阶：记一条不报警的事件；回到选定平台时记用了多久（统计用，不报警）。"""
        drop = getattr(self, '_step_drop', None)
        if on_step and drop is None:
            self._step_drop = (pid, now)
            self._record({'timestamp': now, 'kind': 'merged_step_drop', 'platform_id': pid,
                          'x': None if x is None else round(x, 1)})
        elif not on_step and drop is not None and pid == self._single.plan.platform_id:
            self._step_drop = None
            self._record({'timestamp': now, 'kind': 'merged_step_return', 'from_platform': drop[0],
                          'seconds': round(now-drop[1], 2)})

    def overlay_extras(self):
        """感知线程画总览标注时读取；运行单平台且追怪开时为追怪范围，否则 None。"""
        return getattr(self, '_chase_zone', None) if self.running else None

    def _blind_tick(self, perception, now, single, eligible, dead):
        """攻击盲区（飞侠系 / 弓箭手系远程技能）：本拍的等穿过 / 退一步决策，并记录盲区事件。

        事件：blind_zone（某只怪第一次被判为卡在盲区，或决策在等 / 退之间切换）、
        blind_zone_end（这只怪进了技能框、死了或不见了，记从进盲区到结束用了多久）。
        """
        from src.combat.blind_zone import plan_blind
        episodes = self.__dict__.setdefault('_blind_episodes', {})
        decision = None
        if eligible and self.caster.blind_zone:
            decision = plan_blind(perception, single.plan.chase_bounds, self.cfg, now=now, dead=dead)
        mobs = {m.get('track_id'): m for m in perception.get('mobs') or ()}
        for track, episode in list(episodes.items()):
            mob = mobs.get(track)
            outcome = ('dead' if track in dead or mob is None or not mob.get('fresh') else
                       'in_range' if mob.get('in_range') else None)
            if outcome is None and (decision is None or decision['track_id'] != track) and now-episode['last'] > 1.:
                outcome = 'left'          # 一秒没再被判为盲区（自己走开、被撞开或别的怪先打）
            if outcome:
                del episodes[track]
                self._record({'timestamp': now, 'kind': 'blind_zone_end', 'track_id': track, 'result': outcome,
                              'action': episode['action'], 'seconds': round(now-episode['start'], 2)})
        if decision is not None:
            episode = episodes.get(decision['track_id'])
            if episode is None or episode['action'] != decision['action']:
                self._record({'timestamp': now, 'kind': 'blind_zone', 'x': perception['pose'].get('x'),
                              'state': single.state, **decision})
                episodes[decision['track_id']] = dict(start=episode['start'] if episode else now,
                                                      action=decision['action'], last=now)
            else:
                episode['last'] = now
        return decision

    def _wave_tick(self, perception, now, single, dead):
        """推进刷怪节拍；返回是否处在「快到刷新、清残怪」窗口。认出新一轮时记一条 wave 事件，
        left = 刷新那一刻选定平台（含合并台阶）上还活着的旧怪数，用来对比清残怪前后的效果。"""
        from src.combat.targeting import live_mobs, mob_platform
        opts = single.opts
        mobs = live_mobs(perception)
        if single.waves.observe(mobs, now):
            waves = single.waves
            graph = self.core.motion.graph
            tolerance = self.cfg['combat']['platform_tolerance_px']
            ids = single.plan.platform_ids
            old = [m for m in mobs if m.get('track_id') not in dead
                   and (m.get('first_seen') is None or m['first_seen'] < waves.last_start-.05)
                   and mob_platform(m, graph, tolerance) in ids]
            self._record({'timestamp': now, 'kind': 'wave', 'start': round(waves.last_start, 3),
                          'period_s': round(waves.period, 3), 'left': len(old),
                          'left_x': [round(m['world'][0]) for m in old], 'urgent_chases': single.urgent_chases})
        return bool(opts.get('wave_clear', True)) and single.waves.urgent(now, float(opts.get('wave_urgent_s', 2.)))

    def _spawn_contact_tick(self, perception, now):
        """理论被撞飞（用户 11-18）：新刷的怪第一次认出时，横向离人不到 spawn_contact_px、同一高度，
        记一条 spawn_contact。现在的怪一击必杀，刷出来就死；换成打不死的怪，这些都会把人撞飞一次。"""
        pose = perception.get('pose') or {}
        x, feet = pose.get('x'), pose.get('feet_y')
        if x is None or feet is None:
            return
        limit = float(self.cfg['patrol_route'].get('anchor', {}).get('spawn_contact_px', 48.))
        seen = self.__dict__.setdefault('_contact_seen', set())
        for m in perception.get('mobs') or ():
            track, first, world = m.get('track_id'), m.get('first_seen'), m.get('world')
            if track is None or track in seen or first is None or world is None:
                continue
            seen.add(track)
            if now-float(first) > .4:
                continue                     # 不是刚刷出来的（走进画面、轨迹断了重新起号）
            dx = float(world[0])-float(x)
            if abs(dx) < limit and abs(float(world[1])-float(feet)) <= 40.:
                single = self._single
                spawns = [float(l['x']) for l in (getattr(self, 'map_doc', None) or {}).get('life', ())
                          if l.get('type') == 'm' and abs(float(l.get('cy', l.get('y', 0)))-float(world[1])) <= 40.]
                near = min(spawns, key=lambda s: abs(s-float(world[0]))) if spawns else None
                # spawn_dx：离最近刷新点多远（轨迹断了重新起号的「新怪」多半离刷新点远，统计理论被撞飞时按它过滤）
                self._record({'timestamp': now, 'kind': 'spawn_contact', 'track_id': track,
                              'mob_id': m.get('mob_id'), 'x': round(float(x), 1), 'mob_x': round(float(world[0]), 1),
                              'dx': round(dx, 1), 'state': getattr(single, 'state', None),
                              'age_s': round(now-float(first), 3), 'visual': bool(pose.get('visual')),
                              'spawn_x': near, 'spawn_dx': None if near is None else round(float(world[0])-near, 1)})
        if len(seen) > 4000:
            seen.clear()

    def _hurt_mobs(self, perception, now, pose):
        """残怪：hurt_s 内挨过打、还活着（新鲜、未确认死亡）的怪；以及其中是否有同层、hurt_stay_px 以内的。
        有这样的残怪时不回站点、不收工追击，先把它打完（11-25：75 次回站点里 22 次丢下了活着的残怪）。"""
        from src.combat.chase import chase_settings
        from src.combat.targeting import live_mobs
        opts = chase_settings(self.cfg)
        hurt = getattr(self, '_hurt', None)
        if not hurt:
            return frozenset(), False
        keep = float(opts['hurt_s'])
        for track in [t for t, at in hurt.items() if now-at > keep]:
            del hurt[track]
        alive = [m for m in live_mobs(perception) if m['track_id'] in hurt]
        x, y = pose.get('x'), pose.get('feet_y')
        stay = float(opts['hurt_stay_px'])
        near = (x is not None and y is not None
                and any(abs(float(m['world'][0])-float(x)) <= stay and abs(float(m['world'][1])-float(y)) <= 40.
                        for m in alive))
        return frozenset(m['track_id'] for m in alive), near

    def _anchor_tick(self, perception, now, in_range):
        """推进单平台状态机；返回本 tick 是否允许扫荡按路线点派发移动。"""
        single, pose = self._single, perception['pose']
        pid, x = pose.get('platform'), pose.get('x')
        self._spawn_contact_tick(perception, now)
        # 只认识别层确认过的死亡（有死亡迹象后怪从画面消失 tracker.death_vanish_s 才确认，确认后保持 death_hold_s）。
        # 原来一旦见过死亡就 30 秒都算死（11-04，一击必杀时防将死的怪被读回活怪）；打不死一击的怪挨打时
        # 会被认成死亡，再这样算会丢下还活着的怪去追别的（11-25）。
        self._dead_tracks = dead = {m['track_id']: now for m in perception.get('mobs') or ()
                                    if isinstance(m.get('track_id'), int)
                                    and (str(m.get('action', '')).startswith('die') or m.get('killed_by_hp'))}
        in_range = [m for m in in_range if m.get('track_id') not in dead]
        on_route = (isinstance(pid, int) and pose.get('rope') is None and x is not None
                    and self._patrol_on_route(pid, x))
        # 掉到合并的小台阶上：仍在路线内，但追怪 / 吃花的行走只在选定平台上派发，先按回位处理
        on_platform = on_route and pid == single.plan.platform_id
        self._merged_step_watch(on_route and not on_platform, pid, x, now)
        busy = self.worker is not None
        owner = self._owner if busy else None
        cancellable = busy and self._action_kind == 'walk' and owner in ('sweep', 'anchor_chase', 'flower')
        flower_due = self._flower_tick(now, x, on_platform)
        plan = None
        blind = self._blind_tick(perception, now, single, on_platform and not in_range and not busy
                                 and not flower_due and single.state == 'hold', dead)
        urgent = self._wave_tick(perception, now, single, dead)
        hurt, hurt_near = self._hurt_mobs(perception, now, pose)
        if blind is None and single.plan.chase and on_platform and not in_range and not flower_due:
            platform = self.core.motion.graph.platforms.get(pid)
            plan, reason = plan_chase(perception, platform, single.plan.chase_bounds, self.cfg, now=now,
                                      home_x=single.anchor_x, unreachable=single.session.unreachable(now),
                                      round_trip=single.anchor_on, near_ok=single.session.near_allowed(now) or urgent,
                                      dead=dead, hurt=hurt)
            single.session.note(reason, now)
        self._chase_zone = self._chase_zone_view(single, pid, x) if single.plan.chase and on_platform else None
        command = single.update(now, on_platform=on_platform, x=x if x is not None else math.nan,
                                engaged=bool(in_range), busy=busy, cancellable=cancellable, owner=owner,
                                chase_plan=plan, flower_due=flower_due,
                                blind_step=blind['goal_x'] if blind and blind['action'] == 'step' else None,
                                urgent=urgent, flower_urgent=self._flower_urgent,
                                hurt_near=on_platform and hurt_near)
        while single.events:
            self._record(single.events.pop(0))
        if command == 'cancel':
            reason = 'chase_engage' if owner == 'anchor_chase' and in_range else 'single_switch'
            self._cancel_action(reason)
        elif (isinstance(command, tuple) and command[0] == 'walk' and not busy
              and time.perf_counter() >= getattr(self, '_walk_retry_at', 0.)
              and (self._sweep_hold_until is None or self._flower_return_now(command))
              and (not self.caster.holding or self._may_move_while_attacking(now)
                   or self._flower_return_now(command))):
            # 技能按着（框里还有怪，如吃花途中停下打怪）先打完再走；吃花指令每拍都会重发。
            # 例外：快放花还在等待半径外，松开技能直接回（_submit 先松技能键）
            goal, action_owner = command[1], command[2]
            speed = self.cfg['physics']['walk_speed']
            self._sweep_kind = 'walk'
            self._submit(CombatAction('walk', pid, goal, timeout_s=abs(goal-x)/speed*2.+5.), action_owner, now)
            record = {'timestamp': now, 'kind': action_owner, 'x': x, 'goal_x': goal, 'reason': single.state}
            if action_owner == 'flower':
                # 11-18：第一次去吃花位 / 到点后被撞开回走 / 快放花直接回，分开统计
                record.update(arrived=bool(single.flower_arrived), urgent=bool(getattr(self, '_flower_urgent', False)))
            self._record(record)
        return single.moves
