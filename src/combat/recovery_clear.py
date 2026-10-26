"""恢复动作线程中的有限落地清怪；不追怪、不在空中/绳上攻击、不写同步日志。"""
import math
import time

from src.combat.cast import CastController
from src.combat.grounding import GroundMonitor
from src.combat.targeting import can_attack, live_mobs
from src.common.skills import hit_bounds, intersects, perception_inset, selected_skill
from src.motion.controller import MotionAborted


class RecoveryClear:
    def __init__(self, core, wait, cancelled, *, clock=time.perf_counter):
        self.core, self.cfg = core, core.cfg
        self.wait, self.cancelled, self.clock = wait, cancelled, clock
        self.events = []
        self.ground = GroundMonitor(self.cfg)
        self.caster = CastController(core.driver, self.cfg, clock=clock, wait=wait,
                                     ground_guard=self._grounded)
        self.source = None
        self._last_clear = None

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

    def _targets(self, view):
        inset = perception_inset(view)
        pose = view['pose']
        if inset is None:
            return False
        skill = selected_skill(self.cfg)
        for direction in (('left', 'right') if skill.get('needs_facing') else ('right',)):
            bounds = hit_bounds(skill, direction, inset)
            if bounds is not None and any(intersects(
                    mob.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                    mob.get('min_overlap_area', 0)) for mob in live_mobs(view)):
                return True
        return False

    def __call__(self, source):
        self._check_cancel()
        if not isinstance(source, int):
            return False
        self.source = source
        value = self._view()
        if value is None or not self._targets(value[0]):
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
        self.core.driver.release_all()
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
                self.wait(min(.05, max(0., started+self.cfg['recovery']['clear_mobs_s']-self.clock())))
            released = self.clock()
            self.caster.release()
            if casts:
                # 持续按键可能在松键前刚开始新一轮施法，按完整动作时长留出恢复时间。
                skill = selected_skill(self.cfg)
                duration = float(skill.get('action_duration_ms') or self.caster.interval_s*1000)/1000
                duration += self.cfg['motion'].get('input_latency_ms', 0)/1000
                self.wait(max(0., duration if self.caster.hold_mode else
                              (self.caster.last_cast_time or released)+duration-self.clock()))
                self._check_cancel()
                # 至少取得松攻击键之后的新定位与感知，再把控制交还导航。
                fresh_until = self.clock()+self.ground.stale_s
                while True:
                    value = self._view()
                    if (value is not None and value[1].t > released
                            and value[0]['timestamp'] > released and self._grounded()):
                        break
                    if self.clock() >= fresh_until:
                        raise MotionAborted('清怪后未取得可靠落地定位')
                    self._check_cancel()
                    self.wait(.05)
                self._last_clear = (source, self.clock(), value[1].x)
            return bool(casts)
        except BaseException:
            reason = 'interrupted'
            raise
        finally:
            self.caster.release()
            self.events.append(dict(timestamp=self.clock(), kind='recovery_clear_end', platform=source,
                                    reason=reason, casts=casts, elapsed_s=round(self.clock()-started, 3)))
