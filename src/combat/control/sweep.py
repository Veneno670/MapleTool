"""CombatLoop 的巡逻与战斗执行：路线推进、走着遇怪停步出手、多段按住防腰斩、微停顿蒸汽避让与解卡。"""
import logging
import math
import time

from src.combat.action_result import action_cancelled
from src.combat.approach import cast_reposition_x
from src.combat.cast import cast_latency
from src.combat.sites import load_spawns
from src.combat.targeting import attack_targets, can_attack, live_mobs
from src.common.skills import cast_interval_s
from src.recovery.contract import Clue

# 与 CombatLoop 共用记录器名，控制台日志的来源显示不变。
log = logging.getLogger('src.combat.loop')
ANCHOR_STALL_PAUSE_S = 1.5   # 定点平台上走不动：停下这么久（照常打怪）再走
ANCHOR_STALL_LIMIT = 5       # 连续这么多次走不动才当导航失败交给脱困


class SweepMixin:
    """路线推进、走着遇怪停步出手、多段按住防腰斩与解卡。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def _prepare_sweep(self):
        """未指定路线文件时的兜底构建（仅供内部测试使用；UI 只开放指定单/双平台路线）。"""
        from src.combat.patrol.platform_plan import single_platform_points
        from src.combat.sweep.route import SweepRoute
        graph = self.core.motion.graph
        spawns = load_spawns(self.map_doc, graph, self.cfg)
        pids = list(dict.fromkeys(s.platform_id for s in spawns if s.platform_id in graph.platforms))
        if not pids:
            pids = sorted(graph.platforms)[:1]
        points = []
        for pid in pids:
            sxs = [s.x for s in spawns if s.platform_id == pid]
            points.extend(single_platform_points(graph, pid, self.cfg, spawn_xs=sxs))
        route = SweepRoute(points, graph, self.cfg, 0.0, len(spawns), total_static_spawns=len(spawns), tower=())
        return spawns, route, None

    def _select_sweep_skill(self):
        name = self.cfg['combat'].get('skill', 'thunderbolt')
        self.caster.skill_name = name
        self.caster.interval_s = cast_interval_s(self.cfg, name)

    def _sweep_extra_status(self):
        return {'attributed_kills': self._sweep_attributed_kills}

    def _sweep_skip_tower(self, now, reason):
        if self.sweep.phase != 'tower':
            return False
        point = self.sweep.current
        self.sweep.skip()
        self._sweep_failures = 0
        self._record({'timestamp': now, 'kind': 'sweep_tower_skip', 'platform_id': point.platform_id,
                      'x': point.x, 'reason': reason})
        return True

    def _sweep_arrived(self, now, source):
        point = self.sweep.last_point
        self._visited_platforms.add(point.platform_id)
        if point in self.sweep.main:
            self._visited_points.add(self.sweep.main.index(point))
        self._sweep_failures = 0
        self._record({'timestamp': now, 'kind': 'sweep_waypoint', 'platform_id': point.platform_id,
                      'x': point.x, 'phase': self.sweep.phase, 'next_index': self.sweep.index,
                      'tower_index': self.sweep.tower_index, 'laps': self.sweep.laps,
                      'tower_runs': self.sweep.tower_runs, 'source': source})

    def _sweep_result(self, result, now):
        """导航/行走的真实失败连续计数；停下施法、改道、测谎等主动取消不计。"""
        if action_cancelled(result):
            return True
        if self._sweep_kind == 'walk' and result.get('ok'):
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
                    self.recovery.report(Clue('navigation_failed', now, {
                        'reason': result.get('reason', ''),
                        'platform_id': self._action_platform, 'x': self._action_x,
                        'kind': self._action_kind, 'failures': self._sweep_failures}))
                    self._sweep_failures = 0
        return True

    def _sweep_sample(self, name: str, range_key: str, default_s: float) -> float:
        sampler = getattr(self, '_sweep_timing_sampler', None)
        if sampler is None and not getattr(self, '_sweep_timing_sampler_init', False):
            self._sweep_timing_sampler_init = True
            sc = self.cfg.get('sweep') or {}
            ranges = {}
            for cfg_key, bucket in (('unstick_after_range_s', 'unstick_after'),
                                    ('unstick_cooldown_range_s', 'unstick_cooldown'),
                                    ('no_stop_range_s', 'no_stop'),
                                    ('anchor_stall_pause_range_s', 'anchor_stall_pause')):
                raw = sc.get(cfg_key)
                if isinstance(raw, (list, tuple)) and len(raw) == 3 and float(raw[2]) > float(raw[0]):
                    ranges[bucket] = tuple(float(v) * 1000.0 for v in raw)
            if ranges:
                from src.input.humanize import HoldSampler
                sampler = HoldSampler(ranges, 0.5)
                self._sweep_timing_sampler = sampler
        if sampler is not None and name in sampler.ranges:
            return sampler.seconds(name, default_s)
        return float(default_s)

    def _anchor_walk_stalled(self, result, now):
        """定点平台上走回定点时按住方向不动：先停下打怪、过一会儿再走，不当导航失败。"""
        if (self._anchor is None or self._sweep_kind != 'walk' or '不动' not in str(result.get('reason', ''))
                or self._action_platform != self._anchor.plan.point.platform_id):
            return False
        self._anchor_stalls = getattr(self, '_anchor_stalls', 0) + 1
        if self._anchor_stalls > ANCHOR_STALL_LIMIT:
            return False
        self._anchor_walk_retry_at = now + self._sweep_sample(
            'anchor_stall_pause', 'anchor_stall_pause_range_s', ANCHOR_STALL_PAUSE_S)
        self._record({'timestamp': now, 'kind': 'anchor_walk_stalled', 'stalls': self._anchor_stalls,
                      'reason': result.get('reason', ''), 'x': self._action_x})
        return True

    def _sweep_cast(self, perception, now, mode):
        held = {'left', 'right'} & self.core.driver.active
        direction = next(iter(held)) if mode == 'walking' and len(held) == 1 else None
        if mode == 'walking' and self.cfg['skills'][self.caster.skill_name]['needs_facing'] and not direction:
            return False
        preferred_facing = None
        facing_meta = None
        if mode == 'stationary' and direction is None and hasattr(self, '_choose_push_facing'):
            preferred_facing, facing_meta = self._choose_push_facing(perception, now, holding=False)
        result = self.caster.cast(perception, direction=direction, preferred_facing=preferred_facing)
        if not result.get('ok'):
            return False
        if preferred_facing is not None and facing_meta is not None:
            self._facing_turn_at = now
            self._pending_push_facing = None
            if hasattr(self, '_sample_push_facing_cooldowns'):
                from src.combat.facing_push import push_facing_settings
                self._sample_push_facing_cooldowns(push_facing_settings(self.cfg), bool(facing_meta.get('urgent')))
            self._record({'timestamp': now, 'kind': 'facing_adjust', 'phase': 'pre_cast',
                          'to': preferred_facing, **facing_meta})
        self._last_cast_time = result['cast_time']
        self.stats.total_casts += 1
        self._sweep_counts[f'{mode}_casts'] += 1
        last_tp = getattr(self.core.driver, 'last_teleport_at', None)
        since_tp = (round(result['cast_time'] - float(last_tp), 3)
                    if last_tp is not None and 0.0 <= result['cast_time'] - float(last_tp) <= 10.0 else None)
        mob_hp = {str(m['track_id']): m.get('hp_ratio')
                  for m in perception.get('mobs') or ()
                  if m.get('track_id') in result['track_ids'] and m.get('hp_ratio') is not None}
        self._record({'timestamp': now, 'kind': 'cast', 'mode': mode, 'cast_time': result['cast_time'],
                      'track_ids': result['track_ids'], 'input_mode': result.get('input_mode', 'tap'),
                      'action_kind': self._action_kind if self.worker else None,
                      **({'mob_hp': mob_hp} if mob_hp else {}),
                      **({'since_teleport_s': since_tp} if since_tp is not None else {}),
                      **{k: result[k] for k in ('react_tier', 'react_delay_s') if k in result},
                      **cast_latency(perception, result['cast_time'], result['track_ids'],
                                     max((t for t in (getattr(self.caster, 'released_at', None),
                                                      getattr(self, '_cast_allowed_since', None))
                                          if t is not None), default=None))})
        return True

    def _sweep_unstick(self, now):
        """按住方向键而M3定位不动：小台阶竖直墙需要跳跃，地图拓扑未建模此障碍（E4）。"""
        from src.input.humanize import hold_s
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
            self._sweep_still = (now, pose.x)
            self._sweep_unstick_need_s = None
            return
        if self._sweep_still is None or abs(pose.x-self._sweep_still[1]) > cfg['unstick_px']:
            self._sweep_still = (now, pose.x)
            self._sweep_unstick_need_s = self._sweep_sample('unstick_after', 'unstick_after_range_s', cfg['unstick_after_s'])
            return
        threshold = (self._sweep_unstick_need_s if getattr(self, '_sweep_unstick_need_s', None) is not None
                     else float(cfg['unstick_after_s']))
        cd_need = float(getattr(self, '_sweep_unstick_cd_s', cfg['unstick_cooldown_s']))
        if (now-self._sweep_still[0] < threshold
                or (self._sweep_jump_at is not None and now-self._sweep_jump_at < cd_need)):
            return
        self._sweep_jump_at = now
        self._sweep_unstick_cd_s = self._sweep_sample('unstick_cooldown', 'unstick_cooldown_range_s', cfg['unstick_cooldown_s'])
        self._sweep_still = (now, pose.x)
        self._sweep_unstick_need_s = self._sweep_sample('unstick_after', 'unstick_after_range_s', cfg['unstick_after_s'])
        self._record({'timestamp': now, 'kind': 'sweep_unstick_jump', 'platform_id': pose.platform_id,
                      'x': pose.x, 'direction': sorted(held)})
        self.core.driver.key_down('jump')
        try:
            self._action_cancel.wait(hold_s(self.core.driver, 'jump', cfg['unstick_jump_ms']/1000))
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
        """行走中遇怪要不要停下出手：扫荡、回站点、吃花、下降链途中都停。"""
        if self._owner == 'flower' and getattr(self, '_flower_urgent', False):
            return False
        return (not self._action_cancel.is_set()
                and (self._sweep_no_stop_until is None or now >= self._sweep_no_stop_until))

    def _route_direction(self, pose):
        """路线优先的几种移动里，人物前进的方向（+1 右 / -1 左）；其余情况返回 None。"""
        x = pose.get('x')
        if x is None:
            return None
        single = getattr(self, '_single', None)
        goal = None
        if single is not None and single.state == 'recenter':
            goal = single.anchor_x
        elif single is not None and single.state == 'flower' and single.flower_point is not None:
            if single.flower_arrived and not (self.worker is not None and self._owner == 'flower'):
                return None
            goal = single.flower_point.x
        elif self.worker is not None and self._owner == 'sweep' and self._action_kind == 'navigate':
            held = {'left', 'right'} & self.core.driver.active
            if len(held) == 1:
                return -1 if 'left' in held else 1
            goal = getattr(self, '_action_x', None)
        if goal is None or abs(goal-x) <= self.cfg['motion']['walk_tolerance']:
            return None
        return 1 if goal > x else -1

    def _unhittable_timed_out(self, now) -> bool:
        """多段打怪不设 2.0s 硬腰斩：仅当框内同一批怪连续 max_unhittable_s（5.5~7.5s）既无击杀也无血条下降时，
        才判定为真隔墙/斜坡打不到，允许松键挪步。"""
        since = self._hold_progress_at
        if since is None:
            since = getattr(self.caster, '_held_since', None)
        limit = getattr(self, '_hold_unhittable_limit_s', float(self.cfg['sweep'].get('max_stop_s', 6.5)))
        return since is not None and (now - since) >= limit

    def _may_move_while_attacking(self, now):
        if not self._unhittable_timed_out(now):
            return False
        self._sweep_no_stop_until = now + self._sweep_sample('no_stop', 'no_stop_range_s', 1.5)
        return True

    def _unsafe_trap_here(self, pose) -> bool:
        """当前位置是否处于蒸汽喷口（±steam_clear_px）或岩浆区（trap/area）内：不在此处发起发呆微停顿。"""
        traps = (getattr(self, 'map_doc', None) or {}).get('traps') or ()
        if not traps or not pose:
            return False
        px, py = pose.get('x'), pose.get('feet_y')
        if not (isinstance(px, (int, float)) and isinstance(py, (int, float))
                and math.isfinite(float(px)) and math.isfinite(float(py))):
            return False
        px, py = float(px), float(py)
        steam_px = float(self.cfg['sweep'].get('steam_clear_px', 45.))
        for tr in traps:
            kind = tr.get('kind')
            x1, y1, x2, y2 = (float(tr.get(k, 0)) for k in ('x1', 'y1', 'x2', 'y2'))
            if kind == 'area' and min(x1, x2) <= px <= max(x1, x2) and min(y1, y2) - 12 <= py <= max(y1, y2) + 12:
                return True
            if kind == 'steam' and min(x1, x2) - steam_px <= px <= max(x1, x2) + steam_px and abs(py - max(y1, y2)) <= 60.:
                return True
        return False

    def _sweep_tick(self, perception, now):
        from src.combat.sweep.skills import sweep_cast_view
        held = {'left', 'right'} & self.core.driver.active
        moving = self._sweep_walking(perception)
        direction = next(iter(held)) if moving and len(held) == 1 else None
        perception = sweep_cast_view(perception, self.cfg, direction)
        pose, cfg = perception['pose'], self.cfg['sweep']
        if self.worker and now-self._action_started >= self._action_timeout:
            self._cancel_action('action_timeout')
        self._sweep_unstick(now)
        vertical = bool({'jump', 'up', 'down'} & self.core.driver.active)
        in_range = [m for m in attack_targets(perception, self.cfg) if m.get('in_range')]
        rhythm = getattr(self, '_rhythm', None)
        if rhythm is not None:
            single = self._single
            flower = self._flower
            if rhythm.in_break and single is not None:
                single.waves.observe(live_mobs(perception), now)
                pid, px = pose.get('platform'), pose.get('x')
                on_plat = (isinstance(pid, int) and pose.get('rope') is None and px is not None
                           and self._patrol_on_route(pid, px) and pid == single.plan.platform_id)
                flower_due = self._flower_tick(now, px, on_plat)
            else:
                flower_due = flower is not None and flower.state == 'due'
            wave_left_s = single.waves.time_to_next(now) if single is not None else None
            wave_period_s = (single.waves.period if (single is not None and single.waves.last_start is not None)
                             else None)
            flower_soon = (flower is not None and flower.state == 'idle' and (
                flower.retry_at is not None or (
                    flower.seen_buff and flower.remaining is not None
                    and 0.0 < flower.remaining <= float(getattr(flower, '_lead_s', flower.opts.get('lead_s', 15.))) + 12.0)))
            live_in_range = [m for m in live_mobs(perception) if m.get('in_range')]
            safe_break = (self.worker is None and not self.caster.holding and not live_in_range
                          and not flower_due and not flower_soon
                          and pose.get('grounded') is True and pose.get('rope') is None
                          and not self._unsafe_trap_here(pose)
                          and (single is None or single.state == 'hold'))
            wake_reason = rhythm.evaluate_wake(pose, in_range, flower_due=flower_due, now=now) if rhythm.in_break else None
            for ev in rhythm.tick(now, safe_to_start=safe_break, urgent_wake=bool(wake_reason),
                                  wake_reason=wake_reason, wave_left_s=wave_left_s,
                                  wave_period_s=wave_period_s, start_pose=pose):
                self._record(ev)
            rhythm.apply_scales(self.core.driver, self.caster)
            if getattr(self, '_multi_clear_sampler', None) is not None and rhythm.drift_enabled:
                self._multi_clear_sampler.scale = rhythm.scale
            if rhythm.in_break:
                self._progress = now
                self._note_motion_progress(now)
                return
        walking = self._sweep_walking(perception)
        targets = in_range
        route_dir = self._route_direction(pose)
        if route_dir is not None:
            from src.combat.recovery_clear import on_path
            targets = on_path(in_range, pose['x'], route_dir, float(self.cfg['combat'].get('path_behind_px', 10)))
            if self.caster.holding and not targets:
                delay_fn = getattr(self.caster, 'should_delay_behind_release', None)
                if delay_fn is None or not delay_fn(now, perception):
                    self._release_cast('only_behind', now, perception)
            else:
                clear_fn = getattr(self.caster, 'clear_behind_release', None)
                if clear_fn is not None:
                    clear_fn()
        else:
            clear_fn = getattr(self.caster, 'clear_behind_release', None)
            if clear_fn is not None:
                clear_fn()
        if self.caster.holding and targets and self._unhittable_timed_out(now):
            held_since = getattr(self.caster, '_held_since', now)
            limit = getattr(self, '_hold_unhittable_limit_s', float(cfg.get('max_stop_s', 6.5)))
            self._record({'timestamp': now, 'kind': 'unhittable_release',
                          'held_s': round(now - held_since, 3), 'limit_s': round(limit, 2),
                          'track_ids': [m.get('track_id') for m in targets],
                          'platform_id': pose.get('platform'), 'x': pose.get('x')})
            self._release_cast('unhittable_timeout', now, perception)
            self._sweep_hold_until = None
            self._sweep_no_stop_until = now + self._sweep_sample('no_stop', 'no_stop_range_s', 1.5)
        if pose.get('grounded') is True or self._sweep_ungrounded_since is None:
            self._sweep_ungrounded_since = now
        if self._single is not None and self._flower is not None:
            pid_f, px_f = pose.get('platform'), pose.get('x')
            on_plat_f = (isinstance(pid_f, int) and pose.get('rope') is None and px_f is not None
                         and self._patrol_on_route(pid_f, px_f) and pid_f == self._single.plan.platform_id)
            self._flower_tick(now, px_f, on_plat_f)
        if not targets and getattr(self.caster, 'facing_ready_at', None) is not None:
            self.caster.facing_ready_at = None
        urgent_flower_walk = self._urgent_flower_needs_walk(pose)
        reacting = getattr(self.caster, 'reaction_wait', None)
        ready_now = self.caster.ready(now)
        want_cast = (targets and not vertical and not urgent_flower_walk
                     and (reacting is None or reacting(perception) is None)
                     and isinstance(pose.get('platform'), int) and pose.get('rope') is None
                     and (self._platform_patrol_no_rope() or cast_reposition_x(perception, self.core.motion.graph, self.cfg) is None))
        castable = bool(want_cast and ready_now)
        waiting_cd = getattr(self.caster, 'waiting_cast_cooldown', None)
        stop_for_cast = bool(want_cast and (ready_now or (waiting_cd is not None and waiting_cd(now))))
        grounded = pose.get('grounded') is True and can_attack(perception)
        dead = getattr(self, '_dead_tracks', {})
        walk_cast = (castable and grounded and self.cfg['combat'].get('cast_while_walking', True)
                     and walking and any(m.get('track_id') not in dead for m in targets)
                     and bool({'left', 'right'} & self.core.driver.active)
                     and self._stop_for_cast(now))
        if castable and self.worker is None:
            if grounded:
                mode = 'stop' if self._sweep_hold_until is not None else 'stationary'
                if self._sweep_cast(perception, now, mode):
                    self._sweep_hold_until = None
        elif walk_cast:
            if self._sweep_cast(perception, now, 'walking') and self._owner != 'anchor_chase':
                self._sweep_hold_until = now + float(cfg.get('max_stop_s', 6.5))
            self._cancel_action('chase_engage' if self._owner == 'anchor_chase' else 'sweep_attack')
        elif (stop_for_cast and walking and self._owner != 'anchor_chase'
              and self._stop_for_cast(now) and (grounded or not self._action_chain)
              and (grounded or now-self._sweep_ungrounded_since >= (cfg.get('stop_grace_s', 0.) if self.sweep.flow else 0.))):
            self._sweep_hold_until = now + float(cfg.get('max_stop_s', 6.5))
            self._record({'timestamp': now, 'kind': 'sweep_stop_for_cast', 'platform_id': pose.get('platform')})
            self._cancel_action('sweep_stop_cast')
        if self._sweep_hold_until is not None and (not targets or self._unhittable_timed_out(now)):
            if targets:
                self._sweep_no_stop_until = now + self._sweep_sample('no_stop', 'no_stop_range_s', 1.5)
            self._sweep_hold_until = None
        if self._single:
            moves = self._anchor_tick(perception, now, in_range)
        elif self._custom_route and self._custom_route.get('patrol_mode') == 'multi':
            moves = self._multi_tick(perception, now, in_range)
        else:
            moves = True
        if moves and now < getattr(self, '_anchor_walk_retry_at', 0.):
            moves = False
        if moves and time.perf_counter() < getattr(self, '_walk_retry_at', 0.):
            moves = False
        if moves and self.caster.holding and not self._may_move_while_attacking(now):
            moves = False
        if (moves and targets and getattr(self.caster, 'facing_ready_at', None) is not None
                and now < self.caster.facing_ready_at):
            moves = False
        if self.worker is None and self._sweep_hold_until is None and moves:
            self.sweep.navigation_penalties = dict(getattr(self.core.navigator, 'penalty', {}))
            action, kind = self.sweep.next_action(pose)
            for _ in range(len(self.sweep.main)+len(self.sweep.tower)
                           if self.sweep.flow else 1):
                if kind not in ('arrived', 'passed'):
                    break
                self._sweep_arrived(now, 'pose' if kind == 'arrived' else 'pass_through')
                action, kind = self.sweep.next_action(pose)
            if action:
                if (self._single is not None and self._single.state == 'recenter'
                        and kind == 'walk' and action.kind == 'walk'
                        and action.platform_id == self._single.plan.platform_id
                        and self._single.recenter_x is not None):
                    from dataclasses import replace
                    action = replace(action, x=float(self._single.recenter_x))
                self._sweep_kind = kind
                self._submit(action, 'sweep', now)
            elif kind == 'no_path':
                self._sweep_failures += 1
                if self._sweep_failures >= cfg['max_nav_failures'] and not self._sweep_skip_tower(now, 'no_path'):
                    self.recovery.report(Clue('navigation_failed', now, {
                        'reason': 'no_path', 'platform_id': pose.get('platform'),
                        'x': pose.get('x'), 'kind': kind, 'failures': self._sweep_failures}))
                    self._sweep_failures = 0
        signature = (self.sweep.index, self.sweep.laps, self.stats.total_casts)
        if self.caster.holding:
            self._progress = now
        if signature != self._last_signature:
            self._progress, self._last_signature = now, signature
        self._note_motion_progress(now)
