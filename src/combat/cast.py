"""技能施法门控；单调时钟记录真实按键，冷却不会因会话重启缩短。"""
import time
import threading

from src.common.skills import cast_interval_s
from src.input.humanize import hold_s
from src.combat.targeting import live_mobs, can_attack


def cast_latency(perception, cast_time, track_ids, released_at=None):
    """出手延迟：目标里最早进技能框的那一帧 → 按下技能键；以及按键时所用感知帧已经过去多久。

    怪一直在框里、中途因为被撞开/离地松了键，或会话暂停后才恢复（``released_at``），从那一刻重新算：
    10-31 实测 184 次里慢的 7 次全是站着施法被怪撞开 80–95px、落地后重新出手，不是看到怪后反应慢。"""
    attack = (perception or {}).get('attack') or {}
    since = attack.get('in_range_since') or {}
    first = [since[t] for t in track_ids if t in since]
    out = {}
    if first:
        start = min(first)
        if released_at is not None and released_at > start:
            out['since_first_s'] = round(cast_time - start, 3)
            start = released_at
        out['reaction_s'] = round(cast_time - start, 3)
    stamp = (perception or {}).get('timestamp')
    if isinstance(stamp, (int, float)):
        out['frame_age_s'] = round(cast_time - stamp, 3)
    return out


class ReactionDelay:
    """新进技能框的怪第一次出手前的反应延迟（11-28）。

    11-27 实测：从工具第一次看到怪进框的那一帧到按键中位 50ms、72% 不到 100ms；再加上怪物识别间隔
    （约 12 次/秒，平均 40ms）和采集卡延迟，游戏那边看到的反应中位约 130~140ms，比人快。
    延迟从进框那一帧（in_range_since，即该帧采到的时刻）算起，工具自身处理时间被吸收在里面。两档：
    - sudden：进框前看到它不到 sudden_within_s（刚刷新、从画面外进来）——人要先看到再反应；
    - expected：早就看得见（自己走过去、看着它走进来）——人提前准备好，进框差不多就按。
    每只怪进框时抽一次（同一次进框不重抽）。只管新进框的第一次出手：松键后同一只怪重新出手不等。"""

    def __init__(self, sudden, expected, sudden_within_s: float = 0.5, sigma: float = 0.5, rng=None):
        from src.input.humanize import HoldSampler
        self.sampler = HoldSampler({'sudden': sudden, 'expected': expected}, sigma, rng)
        self.sudden_within_s = float(sudden_within_s)
        self._plans = {}          # track_id -> (进框时刻, 延迟秒, 档位)

    @classmethod
    def from_cfg(cls, c, rng=None):
        """combat.attack_reaction；没配或 enabled: false 返回 None（立即出手，原行为）。"""
        if not c or not c.get('enabled', True):
            return None
        return cls(c.get('sudden_ms', (90, 170, 350)), c.get('expected_ms', (30, 60, 150)),
                   c.get('sudden_within_s', 0.5), c.get('sigma', 0.5), rng)

    def _plan(self, track_id, since, first_seen):
        plan = self._plans.get(track_id)
        if plan is None or plan[0] != since:
            tier = ('sudden' if not isinstance(first_seen, (int, float)) or since - first_seen < self.sudden_within_s
                    else 'expected')
            plan = (since, self.sampler.seconds(tier, 0.0), tier)
            self._plans[track_id] = plan
        return plan

    def decisive(self, perception, released_at=None):
        """框内活怪里最早可以出手的那一只：{'track_id','tier','delay_s','ready_at'}；
        松键后同一只怪重新出手（进框早于松键）返回 None（不等）；没有进框时刻的信息也返回 None。"""
        attack = (perception or {}).get('attack') or {}
        since = attack.get('in_range_since') or {}
        best = None
        for m in live_mobs(perception):
            if not m.get('in_range'):
                continue
            tid = m['track_id']
            start = since.get(tid)
            if not isinstance(start, (int, float)):
                continue
            if released_at is not None and released_at > start:
                return None
            _, delay, tier = self._plan(tid, start, m.get('first_seen'))
            ready = start + delay
            if best is None or ready < best['ready_at']:
                best = {'track_id': tid, 'tier': tier, 'delay_s': round(delay, 3), 'ready_at': ready}
        for tid in [t for t in self._plans if t not in since]:
            del self._plans[tid]               # 出了框的怪：下次进框重新抽
        return best


def _react_fields(plan):
    """施法记录里带上这次出手按的反应计划（复盘对照实际出手延迟）。"""
    return {} if plan is None else {'react_tier': plan['tier'], 'react_delay_s': plan['delay_s']}


def release_latency(perception, release_time):
    """松键延迟：技能框里最后一只活怪消失的那一帧 → 松开技能键（框里还有怪就松键时为 None）。"""
    empty = ((perception or {}).get('attack') or {}).get('empty_since')
    return None if empty is None else round(release_time - empty, 3)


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
        self.released_at = None         # 最近一次松开按住的技能键（出手延迟度量用）
        self._held_key = None
        self._held_skill = None
        self._held_since = None         # 按住技能键的时刻（估算施法后摇用）
        self._airborne_since = None     # 按着技能时短暂离地（被撞击退）的起点，见 maintain
        self.knockback_hold_s = float(cfg['combat'].get('knockback_hold_s', .5))
        self.reaction = ReactionDelay.from_cfg(cfg['combat'].get('attack_reaction'))
        self.reaction_ready_at = None
        self._lock = threading.RLock()

    def reaction_wait(self, perception, now=None):
        """还在等出手反应时返回那只怪的计划（含 ready_at），可以出手返回 None。按着技能时不等。"""
        if self.reaction is None or self.holding:
            self.reaction_ready_at = None
            return None
        plan = self.reaction.decisive(perception, self.released_at)
        now = self.clock() if now is None else now
        waiting = plan is not None and now < plan['ready_at']
        self.reaction_ready_at = plan['ready_at'] if waiting else None    # 战斗循环按它提前醒来，不等下一拍
        return plan if waiting else None

    @property
    def blind_zone(self):
        """当前主攻技能是否有攻击盲区（飞侠系 / 弓箭手系的远程技能）；扫荡可能中途换技能，每次现算。"""
        from src.combat.blind_zone import blind_zone_enabled
        return blind_zone_enabled(self.cfg, self.cfg['skills'][self.skill_name])

    @property
    def hold_mode(self):
        return self.cfg['combat'].get('attack_mode', 'tap') == 'hold'

    @property
    def holding(self):
        return self._held_key is not None and self._held_key in self.driver.active

    def recovery_s(self):
        """一次施法动作的时长（后摇做完才能移动）：combat.cast_recovery_ms，默认取 Bundle 特效 7 帧×75ms。"""
        return max(0., float(self.cfg['combat'].get('cast_recovery_ms', 525))) / 1000

    def _hold_movement(self, since, released):
        """按住期间游戏每做完一次动作就接着放下一次；松开时这一次还要做完，之后才允许按移动键。"""
        hold = getattr(self.driver, 'hold_movement_until', None)
        period = self.recovery_s()
        if hold is None or since is None or period <= 0:
            return
        elapsed = max(0., released-since)
        hold(released + period - elapsed % period)

    def release(self, reason: str = 'other'):
        """reason 记进 cast_release 事件，说明按住的技能为什么松开（11-25 打不死一击时松键偏多，要分清原因）。"""
        with self._lock:
            if self._held_key is not None:
                self.last_release_reason = reason
                self.driver.key_up(self._held_key)
                self.released_at = self.clock()
                self._hold_movement(self._held_since, self.released_at)
            self._held_key = self._held_skill = None
            self._held_since = None
            self._airborne_since = None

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
            reason = ('mode' if not self.hold_mode or self._held_skill != self.skill_name
                      else 'not_allowed' if not allowed          # 跳/上/下键按着、非行走动作在跑、要挪位置
                      else 'cannot_attack' if not can_attack(perception)
                      else 'no_target' if not targets            # 内缩命中范围里（需朝向时只算面前）没有活怪
                      else 'not_grounded' if self.ground_guard is not None and not self.ground_guard()
                      else None)
            airborne = reason in ('cannot_attack', 'not_grounded') and pose.get('rope') is None
            if airborne:
                # 被怪撞得击退、小跳一下（11-25：闪空时人被横推中位 33px、脚底高约 17px，旁边有怪）：手动时手指还按着，
                # 落地就接着放。knockback_hold_s 内不松键；松了再按要等落地确认和下一次决策，约 400ms。
                # 244 次「不能出手」松键里真正长时间离地的只有 39 次。
                now = self.clock()
                if self._airborne_since is None:
                    self._airborne_since = now
                if now - self._airborne_since < self.knockback_hold_s:
                    return
            else:
                self._airborne_since = None
            if reason is not None:
                self.release(reason)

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
        if not can_attack(perception):
            return {'ok': False, 'reason': 'player_not_grounded'}
        from src.common.skills import hit_bounds, intersects, perception_inset
        inset = perception_inset(perception)
        if inset is None:
            return {'ok': False, 'reason': 'position_uncertain'}
        mobs = [m for m in live_mobs(perception) if m.get('in_range')]
        if not self.ready() or (not mobs and not self.cfg['skills'][self.skill_name].get('needs_facing')):
            return {'ok': False, 'reason': 'no_target_or_cooldown'}
        if self.reaction_wait(perception) is not None:
            return {'ok': False, 'reason': 'reaction_wait'}
        react = None if self.reaction is None else self.reaction.decisive(perception, self.released_at)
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
            urgency = dict.fromkeys(directions, 0.)
            if self.blind_zone:
                # 有攻击盲区的技能：先朝「快走进盲区」的怪打（迎面走来的那只），再看距离
                from src.combat.blind_zone import approach_eta
                now = self.clock()
                urgency = {d: -min((approach_eta(m, pose['x'], now, self.cfg, skill) for m in choices[d]),
                                   default=float('inf')) for d in directions}
            facing = max(directions, key=lambda d: (min(len(choices[d]), int(skill['mob_count'])),
                                                    urgency[d],
                                                    -min((abs(m['world'][0]-pose['x']) for m in choices[d]), default=float('inf')),
                                                    -min((m['track_id'] for m in choices[d]), default=float('inf')),
                                                    d == self.driver.facing))
            mobs = sorted(choices[facing], key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
            if not mobs:
                return {'ok': False, 'reason': 'no_target_or_cooldown'}
            if direction is None and facing != self.driver.facing:
                self.driver.key_down(facing)
                try:
                    if self.wait(hold_s(self.driver, 'facing', self.cfg['combat']['facing_tap_ms']/1000)):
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
            self._held_since = self.last_cast_time
            try:
                if self.on_cast is not None:
                    self.on_cast()
            except BaseException:
                self.release()
                raise
            return {'ok': True, 'cast_time': self.last_cast_time, 'input_mode': 'hold',
                    'track_ids': [m['track_id'] for m in candidates], **_react_fields(react)}
        try:
            if self.on_cast is not None:
                self.on_cast()
            self.wait(hold_s(self.driver, 'attack', self.cfg['combat']['attack_ms']/1000))
        finally:
            self.driver.key_up(key)
            self._hold_movement(self.last_cast_time, self.clock())
        # 这些 ID 只是本次候选，不能当作真实命中或击杀。
        return {'ok': True, 'cast_time': self.last_cast_time,
                'track_ids': [m['track_id'] for m in candidates], **_react_fields(react)}
