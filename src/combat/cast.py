"""技能施法门控；单调时钟记录真实按键，冷却不会因会话重启缩短。"""
import time
import threading

from src.common.skills import cast_interval_s
from src.input.humanize import hold_s
from src.combat.targeting import attack_targets, can_attack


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

    def __init__(self, sudden, expected, sudden_within_s: float = 0.5, sigma: float = 0.5, rng=None,
                 recast=None):
        from src.input.humanize import HoldSampler
        ranges = {'sudden': sudden, 'expected': expected}
        if recast is not None:
            ranges['recast'] = recast
        self.sampler = HoldSampler(ranges, sigma, rng)
        self.sudden_within_s = float(sudden_within_s)
        self._plans = {}          # track_id -> (进框时刻, 延迟秒, 档位)
        self._recast_plans = {}   # track_id -> (released_at, anchor_ts, 延迟秒)

    @classmethod
    def from_cfg(cls, c, rng=None):
        """combat.attack_reaction；没配或 enabled: false 返回 None（立即出手，原行为）。"""
        if not c or not c.get('enabled', True):
            return None
        recast = c.get('recast_ms')
        return cls(c.get('sudden_ms', (110, 165, 310)), c.get('expected_ms', (40, 65, 145)),
                   c.get('sudden_within_s', 0.5), c.get('sigma', 0.5), rng,
                   recast=recast if recast else None)

    def _plan(self, track_id, since, first_seen):
        plan = self._plans.get(track_id)
        if plan is None or plan[0] != since:
            tier = ('sudden' if not isinstance(first_seen, (int, float)) or since - first_seen < self.sudden_within_s
                    else 'expected')
            plan = (since, self.sampler.seconds(tier, 0.0), tier)
            self._plans[track_id] = plan
        return plan

    def _plan_recast(self, track_id, released_at, anchor_ts):
        plan = self._recast_plans.get(track_id)
        if plan is None or plan[0] != released_at:
            plan = (released_at, anchor_ts, self.sampler.seconds('recast', 0.0))
            self._recast_plans[track_id] = plan
        return plan

    def decisive(self, perception, released_at=None, cfg=None):
        """框内活怪里最早可以出手的那一只：{'track_id','tier','delay_s','ready_at'}；
        松键后同一只怪重新出手：配了 recast_ms 时按复现帧起算一档紧凑复打延迟，未配时返回 None；
        没有进框时刻的信息也返回 None。"""
        attack = (perception or {}).get('attack') or {}
        since = attack.get('in_range_since') or {}
        obs_ts = (perception or {}).get('timestamp')
        has_recast = 'recast' in self.sampler.ranges
        best = None
        for m in attack_targets(perception, cfg):
            if not m.get('in_range'):
                continue
            tid = m['track_id']
            start = since.get(tid)
            if not isinstance(start, (int, float)):
                continue
            if released_at is not None and released_at > start:
                if not has_recast:
                    return None
                anchor = obs_ts if isinstance(obs_ts, (int, float)) and obs_ts >= released_at else released_at
                _, anchor_ts, delay = self._plan_recast(tid, released_at, anchor)
                tier, ready = 'recast', anchor_ts + delay
            else:
                _, delay, tier = self._plan(tid, start, m.get('first_seen'))
                ready = start + delay
            if best is None or ready < best['ready_at']:
                best = {'track_id': tid, 'tier': tier, 'delay_s': round(delay, 3), 'ready_at': ready}
        for tid in [t for t in self._plans if t not in since]:
            del self._plans[tid]               # 出了框的怪：下次进框重新抽
        for tid in [t for t in self._recast_plans if t not in since]:
            del self._recast_plans[tid]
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
        self._tap_interval_s = self.interval_s
        self.last_cast_time = None
        self.chase_teleport_not_before = 0.
        self.released_at = None         # 最近一次松开按住的技能键（出手延迟度量用）
        self._held_key = None
        self._held_skill = None
        self._held_since = None         # 按住技能键的时刻（估算施法后摇用）
        self._min_hold_s = 0.0          # 12-04 本次按住最短时长（仅对 no_target 生效，防 0~20ms 超短微按）
        self._repress_ready_at = 0.0    # 12-04 松开后最早允许再次按下技能键的时刻（防 0ms 瞬断）
        self._airborne_since = None     # 按着技能时短暂离地（被撞击退）的起点，见 maintain
        self._airborne_limit_s = None   # 本次短暂离地抽样的不松键宽限时长
        self.knockback_hold_s = float(cfg['combat'].get('knockback_hold_s', .5))
        self.reaction = ReactionDelay.from_cfg(cfg['combat'].get('attack_reaction'))
        rel_cfg = cfg['combat'].get('release_reaction') or {}
        self.release_reaction = None
        if rel_cfg.get('enabled', False):
            from src.input.humanize import HoldSampler
            self.release_reaction = HoldSampler({'release': rel_cfg.get('delay_ms', (140, 160, 240))},
                                                float(rel_cfg.get('sigma', 0.5)))
        self._release_plan = None       # (empty_since, delay_s)：同一次空框只抽一次松键反应延迟
        self._behind_since = None       # only_behind 首次出现时刻（防 0ms 微按与 10~30ms 瞬间松手）
        self._behind_plan = None        # (behind_since, delay_s)
        self.reaction_ready_at = None
        self.repress_ready_at = None
        self.release_ready_at = None
        self.behind_release_ready_at = None
        self.min_hold_ready_at = None
        self.facing_ready_at = None
        self._lock = threading.RLock()

    def next_wakeup_at(self):
        """返回战斗循环应提前唤醒的最早截止时刻（出手反应 / 松键反应 / 重按冷却 / 最短按住 / 转身等待）。"""
        ts = [t for t in (self.reaction_ready_at, self.repress_ready_at,
                          self.release_ready_at, self.behind_release_ready_at,
                          self.min_hold_ready_at, self.facing_ready_at) if t is not None]
        return min(ts) if ts else None

    def reaction_wait(self, perception, now=None):
        """还在等出手反应时返回那只怪的计划（含 ready_at），可以出手返回 None。按着技能时不等。"""
        if self.reaction is None or self.holding:
            self.reaction_ready_at = None
            return None
        plan = self.reaction.decisive(perception, self.released_at, self.cfg)
        now = self.clock() if now is None else now
        waiting = plan is not None and now < plan['ready_at']
        self.reaction_ready_at = plan['ready_at'] if waiting else None    # 战斗循环按它提前醒来，不等下一拍
        return plan if waiting else None

    @property
    def hold_mode(self):
        return self.cfg['combat'].get('attack_mode', 'tap') == 'hold'

    @property
    def holding(self):
        return self._held_key is not None and self._held_key in self.driver.active

    def recovery_s(self):
        """一次施法动作的时长（后摇做完才能移动）：支持按技能单独覆写 cast_recovery_ms，默认回退 combat.cast_recovery_ms。"""
        skill = (self.cfg.get('skills') or {}).get(self.skill_name) or {}
        ms = skill.get('cast_recovery_ms')
        if ms is None:
            ms = self.cfg['combat'].get('cast_recovery_ms', 525)
        return max(0., float(ms)) / 1000

    def _hold_movement(self, since, released):
        """按住期间游戏每做完一次动作就接着放下一次；松开时这一次还要做完，之后才允许按移动键。"""
        gap_ms = self.cfg['combat'].get('cast_to_teleport_ms')
        if gap_ms is None:
            gap_ms = self.cfg['combat'].get('chase', {}).get('cast_to_teleport_ms', 300)
        gap_s = hold_s(self.driver, 'cast_to_teleport', max(0., float(gap_ms)) / 1000)
        ready_at = released + gap_s
        self.chase_teleport_not_before = ready_at
        self.driver.teleport_ready_at = ready_at
        rev_s = hold_s(self.driver, 'cast_to_reverse_teleport', 0.0)
        self.driver.reverse_teleport_ready_at = released + rev_s if rev_s > 0 else ready_at
        self.driver.last_cast_release_at = released
        hold = getattr(self.driver, 'hold_movement_until', None)
        period = self.recovery_s()
        if hold is None or since is None or period <= 0:
            return
        elapsed = max(0., released-since)
        rem = period - (elapsed % period)
        if elapsed >= period:
            # 多段长按期间键盘重复延迟会让模运算失相；松键后的收招锁移动按偏右随机封顶，防白罚一整轮 780ms 且不堆 520ms 尖峰
            rem = min(rem, hold_s(self.driver, 'cast_recovery_cap', 0.52))
        jitter = hold_s(self.driver, 'cast_recovery_jitter', 0.0)
        hold(released + rem + jitter)

    def release(self, reason: str = 'other'):
        """reason 记进 cast_release 事件，说明按住的技能为什么松开（11-25 打不死一击时松键偏多，要分清原因）。"""
        with self._lock:
            if self._held_key is not None:
                self.last_release_reason = reason
                self.driver.key_up(self._held_key)
                self.released_at = self.clock()
                self._hold_movement(self._held_since, self.released_at)
                repress = hold_s(self.driver, 'attack_repress', 0.0)
                self._repress_ready_at = self.released_at + repress if repress > 0 else 0.0
            self._held_key = self._held_skill = None
            self._held_since = None
            self._min_hold_s = 0.0
            self._airborne_since = None
            self._airborne_limit_s = None
            self._release_plan = None
            self._behind_since = None
            self._behind_plan = None
            self.release_ready_at = None
            self.behind_release_ready_at = None
            self.min_hold_ready_at = None
            self.facing_ready_at = None

    def should_wait_min_hold(self, now: float | None = None) -> bool:
        """常规走位（吃花/回站点/追怪）准备松开按住的攻击键前，若未满本次最短按住时长则先稍等再切，防 0~45ms 超短微按。"""
        with self._lock:
            if not self.holding or self._held_since is None or self._min_hold_s <= 0:
                self.min_hold_ready_at = None
                return False
            now = self.clock() if now is None else float(now)
            until = self._held_since + self._min_hold_s
            if now < until:
                self.min_hold_ready_at = until
                return True
            self.min_hold_ready_at = None
            return False

    def clear_behind_release(self) -> None:
        with self._lock:
            self._behind_since = None
            self._behind_plan = None
            self.behind_release_ready_at = None

    def should_delay_behind_release(self, now: float, perception=None) -> bool:
        """only_behind 提前松键也要遵守最短按住与人类松手反应延迟，避免 0ms 微按与 10~30ms 超人松键。"""
        with self._lock:
            if not self.holding:
                self._behind_since = self._behind_plan = self.behind_release_ready_at = None
                return False
            obs_ts = (perception or {}).get('timestamp')
            empty_since = ((perception or {}).get('attack') or {}).get('empty_since')
            if self._behind_since is None:
                if isinstance(empty_since, (int, float)):
                    self._behind_since = float(empty_since)
                elif isinstance(obs_ts, (int, float)):
                    self._behind_since = float(obs_ts)
                else:
                    self._behind_since = float(now)
            wait_until = None
            if self._held_since is not None and self._min_hold_s > 0:
                wait_until = self._held_since + self._min_hold_s
            if self.release_reaction is not None:
                if self._behind_plan is None or self._behind_plan[0] != self._behind_since:
                    self._behind_plan = (self._behind_since, self.release_reaction.seconds('release', 0.0))
                rel_until = self._behind_plan[0] + self._behind_plan[1]
                wait_until = rel_until if wait_until is None else max(wait_until, rel_until)
            if wait_until is not None and now < wait_until:
                self.behind_release_ready_at = wait_until
                return True
            self.behind_release_ready_at = None
            return False

    def maintain(self, perception, allowed=True):
        """Revalidate a held key each observation; never invent repeated casts."""
        with self._lock:
            if not self.holding:
                self._held_key = self._held_skill = None
                return
            self.facing_ready_at = None
            skill = self.cfg['skills'][self.skill_name]
            from src.common.skills import hit_bounds, hit_mode, hold_hysteresis_px, mob_intersects, perception_inset
            pose = perception.get('pose', {})
            targets = attack_targets(perception, self.cfg)
            inset = perception_inset(perception)
            mode = hit_mode(self.cfg)
            hyst = hold_hysteresis_px(self.cfg) if mode == 'foot' else 0.0
            if skill.get('needs_facing') and can_attack(perception) and inset is not None:
                bounds = hit_bounds(skill, self.driver.facing, inset)
                targets = [] if bounds is None else [
                    m for m in targets if mob_intersects(
                        m.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                        m.get('min_overlap_area', 0), mode=mode,
                        foot_x=(float(m['world'][0]) if m.get('world') else None),
                        hold_hysteresis_px=hyst)]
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
                # 落地就接着放。knockback_hold 内不松键；松了再按要等落地确认和下一次决策，约 400ms。
                # 244 次「不能出手」松键里真正长时间离地的只有 39 次。
                if self.knockback_hold_s > 0:
                    now = self.clock()
                    if self._airborne_since is None:
                        self._airborne_since = now
                        self._airborne_limit_s = hold_s(self.driver, 'knockback_hold', self.knockback_hold_s)
                    if now - self._airborne_since < (self._airborne_limit_s or self.knockback_hold_s):
                        return
            else:
                self._airborne_since = None
                self._airborne_limit_s = None
            if reason == 'no_target':
                now = self.clock()
                wait_until = None
                if self._held_since is not None and self._min_hold_s > 0:
                    wait_until = self._held_since + self._min_hold_s
                empty_since = ((perception or {}).get('attack') or {}).get('empty_since')
                if self.release_reaction is not None and isinstance(empty_since, (int, float)):
                    if self._release_plan is None or self._release_plan[0] != empty_since:
                        self._release_plan = (empty_since, self.release_reaction.seconds('release', 0.0))
                    rel_until = self._release_plan[0] + self._release_plan[1]
                    wait_until = rel_until if wait_until is None else max(wait_until, rel_until)
                if wait_until is not None and now < wait_until:
                    self.release_ready_at = wait_until
                    return
            else:
                self._release_plan = None
            self.release_ready_at = None
            if reason is not None:
                self.release(reason)

    def ready(self, now=None):
        now = self.clock() if now is None else now
        cast_ready = float(getattr(self.driver, 'cast_ready_at', 0.0) or 0.0)
        if self.hold_mode:
            if self.holding:
                self.repress_ready_at = None
                return False
            wait_until = max(self._repress_ready_at, cast_ready)
            if now < wait_until:
                self.repress_ready_at = wait_until
                return False
            self.repress_ready_at = None
            return True
        wait_until = max(self._repress_ready_at, cast_ready)
        if now < wait_until:
            self.repress_ready_at = wait_until
            return False
        self.repress_ready_at = None
        return self.last_cast_time is None or now >= self.last_cast_time + self._tap_interval_s

    def waiting_cast_cooldown(self, now=None):
        """未按住攻击键、且仅因重按冷却、瞬移后出手底线或等后摇结束再转身而不能立刻出手。"""
        now = self.clock() if now is None else now
        if self.hold_mode and self.holding:
            return False
        cast_ready = float(getattr(self.driver, 'cast_ready_at', 0.0) or 0.0)
        facing_ready = float(self.facing_ready_at or 0.0)
        return now < max(self._repress_ready_at, cast_ready, facing_ready)

    def cast(self, perception, direction=None, preferred_facing=None):
        with self._lock:
            self.maintain(perception)
            return self._cast(perception, direction, preferred_facing=preferred_facing)

    def _cast(self, perception, direction=None, preferred_facing=None):
        if not can_attack(perception):
            return {'ok': False, 'reason': 'player_not_grounded'}
        from src.common.skills import hit_bounds, hit_mode, mob_intersects, perception_inset
        inset = perception_inset(perception)
        if inset is None:
            return {'ok': False, 'reason': 'position_uncertain'}
        mode = hit_mode(self.cfg)
        mobs = [m for m in attack_targets(perception, self.cfg) if m.get('in_range')]
        if not self.ready() or (not mobs and not self.cfg['skills'][self.skill_name].get('needs_facing')):
            return {'ok': False, 'reason': 'no_target_or_cooldown'}
        if self.reaction_wait(perception) is not None:
            return {'ok': False, 'reason': 'reaction_wait'}
        react = None if self.reaction is None else self.reaction.decisive(perception, self.released_at, self.cfg)
        skill = self.cfg['skills'][self.skill_name]
        pose = perception['pose']
        mobs.sort(key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
        self.facing_ready_at = None
        cur_facing = (self.driver.effective_facing() if hasattr(self.driver, 'effective_facing')
                      else getattr(self.driver, 'facing', None))
        ready_fn = getattr(self.driver, 'movement_ready_at', None)
        if skill['needs_facing']:
            directions = (direction,) if direction in ('left', 'right') else ('left', 'right')
            choices = {}
            for facing in directions:
                bounds = hit_bounds(skill, facing, inset)
                choices[facing] = [] if bounds is None else [
                    m for m in attack_targets(perception, self.cfg)
                    if mob_intersects(m.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                                      m.get('min_overlap_area', 0), mode=mode,
                                      foot_x=(float(m['world'][0]) if m.get('world') else None))]
            facing = max(directions, key=lambda d: (min(len(choices[d]), int(skill['mob_count'])),
                                                    -min((abs(m['world'][0]-pose['x']) for m in choices[d]), default=float('inf')),
                                                    -min((m['track_id'] for m in choices[d]), default=float('inf')),
                                                    d == cur_facing))
            mobs = sorted(choices[facing], key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
            if not mobs:
                return {'ok': False, 'reason': 'no_target_or_cooldown'}
            if direction is None and facing != cur_facing:
                ready_at = float(ready_fn(facing) or 0.0) if ready_fn is not None else 0.0
                if ready_at > self.clock():
                    self.facing_ready_at = ready_at
                    return {'ok': False, 'reason': 'facing_wait'}
                self.driver.key_down(facing)
                try:
                    if self.wait(hold_s(self.driver, 'facing', self.cfg['combat']['facing_tap_ms']/1000)):
                        return {'ok': False, 'reason': 'cancelled'}
                finally:
                    self.driver.key_up(facing)
        elif (direction is None and preferred_facing in ('left', 'right')
              and preferred_facing != cur_facing
              and not ({'left', 'right'} & self.driver.active)):
            # 若仍在施法收招锁移动或反向换向间隙内，非阻塞返回并挂接精确唤醒，杜绝在主循环内硬睡 ~500ms 拖出过期帧与超短按
            ready_at = float(ready_fn(preferred_facing) or 0.0) if ready_fn is not None else 0.0
            if ready_at > self.clock():
                self.facing_ready_at = ready_at
                return {'ok': False, 'reason': 'facing_wait'}
            # 对称技能（如冰咆哮）±21px 推拉面向优化：点按方向键走 facing=[30,40,70]ms 偏右对数正态；
            # exclusive_keys=true 时驱动在 key_down(attack) 自动按 action_gap=[25,38,75]ms 偏右对数正态错开，不重复叠加固定 30ms 尖峰
            self.driver.key_down(preferred_facing)
            try:
                if self.wait(hold_s(self.driver, 'facing', self.cfg['combat']['facing_tap_ms']/1000)):
                    return {'ok': False, 'reason': 'cancelled'}
            finally:
                self.driver.key_up(preferred_facing)
            if not getattr(self.driver, 'exclusive', False):
                gap_s = hold_s(self.driver, 'action_gap',
                               max(0., float(self.cfg['combat'].get('cast_after_move_ms', 30))) / 1000.0)
                if gap_s > 0 and self.wait(gap_s):
                    return {'ok': False, 'reason': 'cancelled'}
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
            self._min_hold_s = hold_s(self.driver, 'attack_min', 0.0)
            self.repress_ready_at = None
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
            released_at = self.clock()
            self._hold_movement(self.last_cast_time, released_at)
            self._tap_interval_s = self.interval_s + hold_s(self.driver, 'tap_interval_jitter', 0.0)
        # 这些 ID 只是本次候选，不能当作真实命中或击杀。
        return {'ok': True, 'cast_time': self.last_cast_time,
                'track_ids': [m['track_id'] for m in candidates], **_react_fields(react)}
