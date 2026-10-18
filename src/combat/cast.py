"""技能施法门控；单调时钟记录真实按键，冷却不会因会话重启缩短。"""
import time
import threading

from src.common.skills import cast_interval_s
from src.combat.targeting import live_mobs, can_attack


class CastController:
    def __init__(self, driver, cfg, clock=time.perf_counter, wait=time.sleep, ground_guard=None,
                 skill_name=None, on_cast=None):
        self.driver, self.cfg, self.clock, self.wait = driver, cfg, clock, wait
        self.ground_guard = ground_guard
        self.on_cast = on_cast
        skill_name = skill_name or cfg['combat'].get('skill', 'thunderbolt')
        self.skill_name = skill_name
        self.interval_s = cast_interval_s(cfg, skill_name)
        self.last_cast_time = None
        self._held_key = None
        self._held_skill = None
        self._held_targets = set()
        self._lock = threading.RLock()

    @property
    def hold_mode(self):
        return self.cfg['combat'].get('attack_mode', 'tap') == 'hold'

    @property
    def holding(self):
        return self._held_key is not None and self._held_key in self.driver.active

    def release(self):
        with self._lock:
            if self._held_key is not None:
                self.driver.key_up(self._held_key)
            self._held_key = self._held_skill = None
            self._held_targets.clear()

    def maintain(self, perception, allowed=True):
        """Revalidate a held key each observation; never invent repeated casts."""
        with self._lock:
            if not self.holding:
                self._held_key = self._held_skill = None
                return
            skill = self.cfg['skills'][self.skill_name]
            from src.common.skills import hit_bounds, intersects, perception_inset
            pose = perception.get('pose', {})
            targets = live_mobs(perception)
            if perception.get('player', {}).get('source') == 'continuity':
                # Only visual evidence for the original targets can sustain a bridged hold.
                targets = [m for m in targets if m.get('track_id') in self._held_targets
                           and 0 <= perception.get('timestamp', 0)-m.get('last_seen', -1e9) <= .15]
            inset = perception_inset(perception)
            if skill.get('needs_facing') and can_attack(perception) and inset is not None:
                bounds = hit_bounds(skill, self.driver.facing, inset)
                targets = [] if bounds is None else [
                    m for m in targets if intersects(m.get('world_bbox'), bounds,
                                                    pose['x'], pose['feet_y'],
                                                    m.get('min_overlap_area', 0))]
            elif inset is None:
                # 位置误差非法：失败关闭，不能把无效误差当成零误差继续按住
                targets = []
            else:
                targets = [m for m in targets if m.get('in_range')]
            if (not self.hold_mode or not allowed or self._held_skill != self.skill_name
                    or not can_attack(perception) or not targets
                    or (self.ground_guard is not None and not self.ground_guard())):
                self.release()
            elif perception.get('player', {}).get('source') != 'continuity':
                self._held_targets = {m['track_id'] for m in targets}

    def ready(self, now=None):
        if self.hold_mode:
            return not self.holding
        now = self.clock() if now is None else now
        return self.last_cast_time is None or now >= self.last_cast_time + self.interval_s

    def cast(self, perception, direction=None):
        with self._lock:
            self.maintain(perception)
            return self._cast(perception, direction)

    def _cast(self, perception, direction=None):
        if perception.get('player', {}).get('source') == 'continuity':
            return {'ok': False, 'reason': 'await_visual_confirmation'}
        if not can_attack(perception):
            return {'ok': False, 'reason': 'player_not_grounded'}
        from src.common.skills import hit_bounds, intersects, perception_inset
        inset = perception_inset(perception)
        if inset is None:
            return {'ok': False, 'reason': 'position_uncertain'}
        mobs = [m for m in live_mobs(perception) if m.get('in_range')]
        if not self.ready() or (not mobs and not self.cfg['skills'][self.skill_name].get('needs_facing')):
            return {'ok': False, 'reason': 'no_target_or_cooldown'}
        skill = self.cfg['skills'][self.skill_name]
        pose = perception['pose']
        mobs.sort(key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
        if skill['needs_facing']:
            directions = (direction,) if direction in ('left', 'right') else ('left', 'right')
            choices = {}
            for facing in directions:
                bounds = hit_bounds(skill, facing, inset)
                choices[facing] = [] if bounds is None else [
                    m for m in live_mobs(perception)
                    if intersects(m.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                                  m.get('min_overlap_area', 0))]
            facing = max(directions, key=lambda d: (min(len(choices[d]), int(skill['mob_count'])),
                                                    -min((abs(m['world'][0]-pose['x']) for m in choices[d]), default=float('inf')),
                                                    -min((m['track_id'] for m in choices[d]), default=float('inf')),
                                                    d == self.driver.facing))
            mobs = sorted(choices[facing], key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
            if not mobs:
                return {'ok': False, 'reason': 'no_target_or_cooldown'}
            if direction is None and facing != self.driver.facing:
                self.driver.key_down(facing)
                try:
                    if self.wait(self.cfg['combat']['facing_tap_ms']/1000):
                        return {'ok': False, 'reason': 'cancelled'}
                finally:
                    self.driver.key_up(facing)
        candidates = mobs[:int(skill['mob_count'])]
        key = skill['key']
        # M4 发布的 Pose 可能比 M3 最新定位慢一帧，按键前再次确认落地。
        if self.ground_guard is not None and not self.ground_guard():
            return {'ok': False, 'reason': 'player_not_grounded'}
        self.driver.key_down(key)
        self.last_cast_time = self.clock()
        if self.hold_mode:
            self._held_key, self._held_skill = key, self.skill_name
            self._held_targets = {m['track_id'] for m in candidates}
            try:
                if self.on_cast is not None:
                    self.on_cast()
            except BaseException:
                self.release()
                raise
            return {'ok': True, 'cast_time': self.last_cast_time, 'input_mode': 'hold',
                    'track_ids': [m['track_id'] for m in candidates]}
        try:
            if self.on_cast is not None:
                self.on_cast()
            self.wait(self.cfg['combat']['attack_ms']/1000)
        finally:
            self.driver.key_up(key)
        # 这些 ID 只是本次候选，不能当作真实命中或击杀。
        return {'ok': True, 'cast_time': self.last_cast_time,
                'track_ids': [m['track_id'] for m in candidates]}
