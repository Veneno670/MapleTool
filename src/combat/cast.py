"""技能施法门控；单调时钟记录真实按键，冷却不会因会话重启缩短。"""
import time

from src.combat.targeting import live_mobs, can_attack


class CastController:
    def __init__(self, driver, cfg, clock=time.perf_counter, wait=time.sleep, ground_guard=None,
                 skill_name='thunderbolt'):
        self.driver, self.cfg, self.clock, self.wait = driver, cfg, clock, wait
        self.ground_guard = ground_guard
        self.skill_name = skill_name
        skill = cfg['skills'][skill_name]
        self.interval_s = max(870., float(skill['cast_interval_ms']), float(cfg['combat']['cooldown_ms'])) / 1000
        self.last_cast_time = None

    def ready(self, now=None):
        now = self.clock() if now is None else now
        return self.last_cast_time is None or now-self.last_cast_time >= self.interval_s

    def cast(self, perception, direction=None):
        if not can_attack(perception):
            return {'ok': False, 'reason': 'player_not_grounded'}
        mobs = [m for m in live_mobs(perception) if m.get('in_range')]
        if not mobs or not self.ready():
            return {'ok': False, 'reason': 'no_target_or_cooldown'}
        skill = self.cfg['skills'][self.skill_name]
        pose = perception['pose']
        mobs.sort(key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
        if skill['needs_facing']:
            facing = direction if direction in ('left', 'right') else (
                'left' if mobs[0]['world'][0] < pose['x'] else 'right')
            # 行走施法不得反向点按，也不能把身后目标记录为本次攻击候选。
            mobs = [m for m in mobs if (m['world'][0] <= pose['x'] if facing == 'left'
                                       else m['world'][0] >= pose['x'])]
            if not mobs:
                return {'ok': False, 'reason': 'no_target_or_cooldown'}
            if direction is None and facing != self.driver.facing:
                self.driver.key_down(facing)
                try:
                    if self.wait(self.cfg['combat']['facing_tap_ms']/1000):
                        return {'ok': False, 'reason': 'cancelled'}
                finally:
                    self.driver.key_up(facing)
        candidates = mobs[:min(6, int(skill['mob_count']))]
        key = skill['key']
        # M4 发布的 Pose 可能比 M3 最新定位慢一帧，按键前再次确认落地。
        if self.ground_guard is not None and not self.ground_guard():
            return {'ok': False, 'reason': 'player_not_grounded'}
        self.driver.key_down(key)
        self.last_cast_time = self.clock()
        try:
            self.wait(self.cfg['combat']['attack_ms']/1000)
        finally:
            self.driver.key_up(key)
        # 这些 ID 只是本次候选，不能当作真实命中或击杀。
        return {'ok': True, 'cast_time': self.last_cast_time,
                'track_ids': [m['track_id'] for m in candidates]}
