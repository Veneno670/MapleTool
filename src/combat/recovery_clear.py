"""恢复动作线程中的有限落地清怪；不追怪、不在空中/绳上攻击、不写同步日志。"""
import math
import time

from src.combat.cast import CastController
from src.combat.grounding import GroundMonitor
from src.combat.targeting import can_attack, live_mobs, mob_platform
from src.common.activity import doing, swap
from src.common.skills import hit_bounds, intersects, perception_inset, selected_skill
from src.input.humanize import hold_s
from src.motion.base import MotionAborted


def path_direction(edge, x, tolerance):
    """走向这条边的方向：还没到起跳区就朝起跳区走；已在起跳区按边的左右方向；上下绳等无左右方向时为 None。"""
    if edge is None or x is None:
        return None
    lo, hi = edge.takeoff
    if x < lo - tolerance:
        return 1
    if x > hi + tolerance:
        return -1
    return {'left': -1, 'right': 1}.get(edge.direction)


def on_path(mobs, x, direction, behind_px):
    """路线前方（含贴身 behind_px 以内）的怪；direction 为 None 时不分前后。"""
    if direction is None:
        return list(mobs)
    return [m for m in mobs if (m['world'][0]-x)*direction >= -behind_px]


class RecoveryClear:
    wants_edge = True     # before_ground_move 会把接下来要走的边传进来

    def __init__(self, core, wait, cancelled, *, clock=time.perf_counter):
        self.core, self.cfg = core, core.cfg
        self.wait, self.cancelled, self.clock = wait, cancelled, clock
        self.events = []
        self.ground = GroundMonitor(self.cfg)
        self.caster = CastController(core.driver, self.cfg, clock=clock, wait=wait,
                                     ground_guard=self._grounded)
        self.source = None
        self.edge = self.goal_x = None
        self._last_clear = None
        # 清怪占用的时间（含放完技能后的收招与重新定位）；不计入动作超时，否则长路线清几次怪就被砍断
        self.spent_s = 0.
        self._busy_since = None
        # 放完技能就把框中的怪当作已死（track_id → 失效时刻），不等死亡动作识别（约 1~1.5s）；
        # 过了收招+宽限仍被识别为活怪的会重新成为目标。本图一次技能即清完（10-31 实测 4/4）。
        self._presumed_dead = {}

    def busy_s(self, now=None):
        """累计清怪时间；战斗线程读取，正在清怪时算到 now 为止。"""
        since = self._busy_since
        now = self.clock() if now is None else now
        return self.spent_s + (max(0., now-since) if since is not None else 0.)

    def _check_cancel(self):
        if self.cancelled() or not self.core._gate():
            raise MotionAborted('急停')

    def _view(self):
        now = self.clock()
        view = self.core.perception_status()
        pose = self.core.motion.get_pose()
        mm = getattr(pose, 'minimap', None)
        stamp = view.get('timestamp')
        identity = view.get('self') or {}
        if (not can_attack(view) or view.get('stale', True) or view.get('error')
                or not isinstance(stamp, (int, float)) or not math.isfinite(stamp)
                or not 0 <= now-stamp <= self.cfg['perception']['stale_s']
                or identity.get('identity') != 'locked'
                or identity.get('position') not in ('visual', 'estimated')
                or pose is None or not pose.ok or pose.platform_id != self.source
                or pose.rope_id is not None or view['pose']['platform'] != self.source
                or not 0 <= now-pose.t <= self.cfg['motion']['pose_timeout']
                or mm is None or not mm.ok or mm.ambiguous or mm.offset_from_hold
                or not math.isfinite(mm.confidence)
                or mm.confidence < self.cfg['perception']['self_tracking']['min_dot_confidence']
                or {'jump', 'up', 'down'} & self.core.driver.active):
            return None
        return view, pose

    def _grounded(self):
        value = self._view()
        return value is not None and self.ground.update(value[1], self.clock())

    def _alive(self, view):
        now = self.clock()
        self._presumed_dead = {k: v for k, v in self._presumed_dead.items() if v > now}
        mobs = live_mobs(view)
        return [m for m in mobs if m.get('track_id') not in self._presumed_dead]

    def _targets(self, view, mobs=None):
        inset = perception_inset(view)
        pose = view['pose']
        if inset is None:
            return False
        skill = selected_skill(self.cfg)
        mobs = self._alive(view) if mobs is None else mobs
        # 跌落回平台途中：只打路线前方的怪，身后的不打（11-08 用户：路线优先）
        tol = self.cfg['motion']['walk_tolerance']
        direction = path_direction(self.edge, pose['x'], tol)
        if self.edge is None and self.goal_x is not None and abs(self.goal_x-pose['x']) > tol:
            direction = 1 if self.goal_x > pose['x'] else -1
        mobs = on_path(mobs, pose['x'], direction, float(self.cfg['combat'].get('path_behind_px', 10)))
        for direction in (('left', 'right') if skill.get('needs_facing') else ('right',)):
            bounds = hit_bounds(skill, direction, inset)
            if bounds is not None and any(intersects(
                    mob.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                    mob.get('min_overlap_area', 0)) for mob in mobs):
                return True
        return False

    def landing_threat(self, source, zone):
        """就要起跳时调用，不按键：落点区间里有没有站在目标平台上、且此刻技能框够得着的活怪。
        10-31：贴墙起跳落在 P18 边缘，0.5s 内被怪推回 P19；起跳前清怪原来只在走向墙边之前做一次。"""
        target, lo, hi = zone
        self.source, self.edge, self.goal_x = source, None, None      # 落点区就在前方，不再分前后
        value = self._view()
        if value is None:
            return False
        view = value[0]
        graph = self.core.motion.graph
        tolerance = self.cfg['combat']['platform_tolerance_px']
        near = [m for m in self._alive(view)
                if lo <= m['world'][0] <= hi and mob_platform(m, graph, tolerance) == target]
        return bool(near) and self._targets(view, near)

    def _skill_duration(self):
        skill = selected_skill(self.cfg)
        duration = float(skill.get('action_duration_ms') or skill.get('cast_recovery_ms')
                         or self.caster.recovery_s()*1000 or self.caster.interval_s*1000)/1000
        return duration + self.cfg['motion'].get('input_latency_ms', 0)/1000

    def _in_lava(self, pose) -> bool:
        combat = getattr(self.core, 'combat', None)
        traps = ((getattr(combat, 'map_doc', None) or {}).get('traps') or ()) if combat is not None else ()
        if not traps or pose is None or not getattr(pose, 'ok', False):
            return False
        px, py = float(pose.x), float(pose.feet_y)
        for tr in traps:
            if tr.get('kind') == 'area':
                x1, y1, x2, y2 = (float(tr.get(k, 0)) for k in ('x1', 'y1', 'x2', 'y2'))
                if min(x1, x2) <= px <= max(x1, x2) and min(y1, y2) - 12 <= py <= max(y1, y2) + 12:
                    return True
        return False

    def __call__(self, source, edge=None, goal_x=None):
        self.edge, self.goal_x = edge, goal_x
        activity = getattr(self.core.motion, 'activity', None)
        with doing(activity, 'clear_ground'):
            return self._clear(source, activity)

    def _clear(self, source, activity):
        self._check_cancel()
        if not isinstance(source, int):
            return False
        self.source = source
        value = self._view()
        if value is None or self._in_lava(value[1]) or not self._targets(value[0]):
            return False
        # 相邻检查点可能是同一个停步位置；刚清过怪就直接进入走位，避免重复耗掉两轮预算。
        if (self._last_clear is not None and source == self._last_clear[0]
                and self.clock()-self._last_clear[1] < .25
                and abs(value[1].x-self._last_clear[2]) < self.cfg['motion']['min_tolerance']):
            return False
        # 新动作边的落地时间必须由新定位帧确认，同一帧反复读取不能累积。
        self.ground = GroundMonitor(self.cfg)
        deadline = self.clock()+self.ground.confirm_s+self.ground.stale_s
        while not self._grounded():
            self._check_cancel()
            value = self._view()
            if value is None or not self._targets(value[0]) or self.clock() >= deadline:
                return False
            self.wait(.05)

        started, casts, reason = self.clock(), 0, 'time_limit'
        swap(activity, 'clear_cast')
        self._busy_since = started
        getattr(self.core.driver, 'release_soft', self.core.driver.release_all)()
        self.events.append(dict(timestamp=started, kind='recovery_clear_start', platform=source))
        try:
            while self.clock()-started < self.cfg['recovery']['clear_mobs_s']:
                self._check_cancel()
                value = self._view()
                if value is None or not self._grounded():
                    reason = 'position_changed'
                    break
                if not self._targets(value[0]):
                    reason = 'no_targets'
                    break
                self.caster.maintain(value[0])
                if self.caster.ready():
                    key_time = (0 if self.caster.hold_mode else self.cfg['combat']['attack_ms']/1000)
                    if selected_skill(self.cfg).get('needs_facing'):
                        key_time += self.cfg['combat']['facing_tap_ms']/1000
                    if self.clock()+key_time >= started+self.cfg['recovery']['clear_mobs_s']:
                        break
                    result = self.caster.cast(value[0])
                    if result.get('ok'):
                        casts += 1
                        self.events.append(dict(timestamp=self.clock(), kind='recovery_clear_cast',
                                                platform=source, **result))
                        if self.cfg['recovery'].get('clear_assume_kill', True):
                            until = (result['cast_time'] + self._skill_duration()
                                     + float(self.cfg['recovery'].get('clear_kill_grace_s', .8)))
                            self._presumed_dead.update({tid: until for tid in result.get('track_ids', ())})
                            # 按住模式也至少按满一次攻击键时长，保证这一发真的放出去
                            min_hold = hold_s(self.core.driver, 'attack_min', self.cfg['combat']['attack_ms'] / 1000)
                            self.wait(max(0., result['cast_time'] + min_hold - self.clock()))
                            continue
                self.wait(min(.05, max(0., started+self.cfg['recovery']['clear_mobs_s']-self.clock())))
            released = self.clock()
            self.caster.release()
            if casts:
                swap(activity, 'clear_recover')
                # 收招：从最后一次按键算起等完整动作时长并叠加偏右随机余量。持续按住超过一个施法间隔时
                # 可能在松键前刚开始新一轮施法，那就从松键起再等完整时长。
                duration = self._skill_duration() + hold_s(self.core.driver, 'cast_recovery_jitter', 0.0)
                last = self.caster.last_cast_time or released
                repeated = self.caster.hold_mode and released-last >= self.caster.interval_s
                self.wait(max(0., (released if repeated else last)+duration-self.clock()))
                self._check_cancel()
                # 交还导航前至少拿到一帧松攻击键之后的小地图定位。这里只为移动服务，不再要求
                # 攻击用的严格条件（人物识别锁定、黄点置信度≥阈值、连续落地确认）：10-31 P20 放完技能后
                # 人物识别短暂「估计/不确定」、置信度 0.69，报「清怪后未取得可靠落地定位」，被算成
                # 这一跳失败加惩罚，导航改走 P22→P21→P17 绕回去。拿不到就照常交还，由动作层自己的定位检查处理。
                swap(activity, 'clear_handback')
                fresh_until = self.clock()+float(self.cfg['recovery'].get('clear_handback_s', 1.))
                pose = None
                while self.clock() < fresh_until:
                    pose = self.core.motion.get_pose()
                    if pose is not None and pose.ok and pose.t > released:
                        break
                    self._check_cancel()
                    self.wait(.05)
                fresh = pose is not None and pose.ok and pose.t > released
                if fresh and (pose.platform_id != source or pose.rope_id is not None):
                    raise MotionAborted('清怪中位置改变')   # 被击退离开平台/上绳：这一跳确实走不了
                x = pose.x if fresh else (value[1].x if value is not None else math.nan)
                self._last_clear = (source, self.clock(), x)
            return bool(casts)
        except BaseException:
            reason = 'interrupted'
            raise
        finally:
            self.caster.release()
            self.spent_s += max(0., self.clock()-started)
            self._busy_since = None
            self.events.append(dict(timestamp=self.clock(), kind='recovery_clear_end', platform=source,
                                    reason=reason, casts=casts, elapsed_s=round(self.clock()-started, 3),
                                    mobs=self._nearby()))

    def _nearby(self, radius=(300., 150.)):
        """清怪结束时人物附近的怪（排查「清完怪还被击飞」）：是否在技能框内、是否被当作已死、动作。"""
        try:
            view = self.core.perception_status()
            pose = view.get('pose') or {}
            px, py = float(pose['x']), float(pose['feet_y'])
            inset = perception_inset(view)
            skill = selected_skill(self.cfg)
            boxes = [] if inset is None else [b for b in (hit_bounds(skill, d, inset) for d in ('left', 'right')) if b]
        except (KeyError, TypeError, ValueError):
            return None
        now, result = self.clock(), []
        for mob in view.get('mobs', []):
            world = mob.get('world')
            if not world or abs(world[0]-px) > radius[0] or abs(world[1]-py) > radius[1]:
                continue
            tid = mob.get('track_id')
            result.append(dict(id=tid, dx=round(world[0]-px), dy=round(world[1]-py), action=mob.get('action'),
                               fresh=mob.get('fresh'), presumed=self._presumed_dead.get(tid, 0) > now,
                               in_box=any(intersects(mob.get('world_bbox'), b, px, py, mob.get('min_overlap_area', 0))
                                          for b in boxes)))
        return result
