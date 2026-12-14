"""技能施法门控；单调时钟记录真实按键，冷却不会因会话重启缩短。"""
import time
import random
import threading

from src.common.skills import cast_interval_s
from src.input.humanize import hold_s
from src.combat.facing_policy import (
    choose_knockback_facing,
    effective_facing,
    should_break_hold_for_rear_collision,
)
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

    def decisive(self, perception, released_at=None):
        """框内活怪里最早可以出手的那一只：{'track_id','tier','delay_s','ready_at'}；
        松键后同一只怪重新出手：配了 recast_ms 时按复现帧起算一档紧凑复打延迟，未配时返回 None；
        没有进框时刻的信息也返回 None。"""
        attack = (perception or {}).get('attack') or {}
        since = attack.get('in_range_since') or {}
        obs_ts = (perception or {}).get('timestamp')
        has_recast = 'recast' in self.sampler.ranges
        best = None
        for m in attack_targets(perception):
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
                 skill_name=None, on_cast=None, rng=None):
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
        self.knockback_hold_s = float(cfg['combat'].get('knockback_hold_s', .5))
        self.reaction = ReactionDelay.from_cfg(cfg['combat'].get('attack_reaction'))
        rel_cfg = cfg['combat'].get('release_reaction') or {}
        self.release_reaction = None
        if rel_cfg.get('enabled', False):
            from src.input.humanize import HoldSampler
            self.release_reaction = HoldSampler({'release': rel_cfg.get('delay_ms', (140, 160, 240))},
                                                float(rel_cfg.get('sigma', 0.5)))
        self._release_plan = None       # (empty_since, delay_s)：同一次空框只抽一次松键反应延迟
        self.reaction_ready_at = None
        self.repress_ready_at = None
        self.release_ready_at = None
        self._last_kb_turn_at = None
        self._last_rear_break_at = None
        self._kb_move_gap = None
        self._kb_tp_gap = None
        self._kb_skip_decision = None
        self._kb_post_hold_safe = None
        self._cd_cache = {}
        self._pending_cast_chained = False
        self._last_cast_chained = False
        self._last_hold_s = 0.0
        self._kb_rng = rng or random.Random()
        self._lock = threading.RLock()

    def next_wakeup_at(self):
        """返回战斗循环应提前唤醒的最早截止时刻（出手反应 / 松键反应 / 重按冷却）。"""
        ts = [t for t in (self.reaction_ready_at, self.repress_ready_at, self.release_ready_at) if t is not None]
        return min(ts) if ts else None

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
        self.driver.last_cast_release_at = released
        hold = getattr(self.driver, 'hold_movement_until', None)
        period = self.recovery_s()
        if hold is None or since is None or period <= 0:
            return
        elapsed = max(0., released-since)
        rem = period - (elapsed % period)
        if elapsed >= period:
            # 多段长按期间键盘重复延迟会让模运算失相；松键后的收招锁移动封顶在 0.52s 以内，防白罚一整轮 780ms
            rem = min(rem, 0.52)
        jitter = hold_s(self.driver, 'cast_recovery_jitter', 0.0)
        hold(released + rem + jitter)

    def release(self, reason: str = 'other'):
        """reason 记进 cast_release 事件，说明按住的技能为什么松开（11-25 打不死一击时松键偏多，要分清原因）。"""
        with self._lock:
            if self._held_key is not None:
                self.last_release_reason = reason
                self.driver.key_up(self._held_key)
                self.released_at = self.clock()
                self._last_hold_s = (
                    max(0.0, self.released_at - self._held_since)
                    if self._held_since is not None else 0.0
                )
                self._last_cast_chained = bool(self._pending_cast_chained)
                self._pending_cast_chained = False
                self._hold_movement(self._held_since, self.released_at)
                repress = hold_s(self.driver, 'attack_repress', 0.0)
                self._repress_ready_at = self.released_at + repress if repress > 0 else 0.0
            self._held_key = self._held_skill = None
            self._held_since = None
            self._min_hold_s = 0.0
            self._airborne_since = None
            self._release_plan = None
            self._pending_cast_chained = False
            self.release_ready_at = None

    def maintain(self, perception, allowed=True, *, platform_context=None):
        """Revalidate a held key each observation; never invent repeated casts."""
        with self._lock:
            if not self.holding:
                self._held_key = self._held_skill = None
                return
            skill = self.cfg['skills'][self.skill_name]
            from src.common.skills import hit_bounds, intersects, perception_inset
            pose = perception.get('pose', {})
            targets = attack_targets(perception, self.cfg)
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
            if (reason is None and not skill.get('needs_facing')
                    and not ({'left', 'right'} & set(getattr(self.driver, 'active', ())))):
                kb_cfg = (self.cfg.get('combat') or {}).get('knockback_facing') or {}
                if kb_cfg.get('enabled', False) and kb_cfg.get('mid_hold_break_enabled', True):
                    now = self.clock()
                    held_s = (now - self._held_since) if self._held_since is not None else 0.0
                    min_s = float(kb_cfg.get('mid_hold_break_min_s', 0.35))
                    if held_s >= min_s:
                        cd_ok = True
                        if self._last_rear_break_at is not None:
                            break_cd = self._cached_cooldown(
                                'mid_hold_break_cooldown',
                                self._last_rear_break_at,
                                float(kb_cfg.get('mid_hold_break_cooldown_s', 2.0)),
                            )
                            cd_ok = now - self._last_rear_break_at >= break_cd
                        if cd_ok and self._last_kb_turn_at is not None:
                            col_cd = self._cached_cooldown(
                                'kb_collision_cooldown',
                                self._last_kb_turn_at,
                                float(kb_cfg.get('avoid_collision_cooldown_s', 0.8)),
                            )
                            turn_at = now + self._expected_post_hold_tail(held_s, kb_cfg)
                            cd_ok = (turn_at - self._last_kb_turn_at) >= col_cd
                        if cd_ok:
                            current = effective_facing(perception, self.driver.facing)
                            if should_break_hold_for_rear_collision(
                                targets, pose, skill, current, kb_cfg,
                                platform=platform_context, now=(perception or {}).get('timestamp'),
                            ):
                                self._last_rear_break_at = now
                                reason = 'kb_rear_danger'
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
        """未按住攻击键、且仅因重按冷却或瞬移后出手底线暂未到点而不能立刻出手。"""
        now = self.clock() if now is None else now
        if self.hold_mode and self.holding:
            return False
        cast_ready = float(getattr(self.driver, 'cast_ready_at', 0.0) or 0.0)
        return now < max(self._repress_ready_at, cast_ready)

    def cast(self, perception, direction=None, *, platform_context=None):
        with self._lock:
            self.maintain(perception, platform_context=platform_context)
            return self._cast(perception, direction, platform_context)

    def _cached_cooldown(self, name: str, anchor, base_s: float) -> float:
        """按 anchor 缓存一次冷却采样，防止等待期间反复重抽并保留 <=0 关闭开关。"""
        base = float(base_s)
        if base <= 0.0:
            return 0.0
        cached = self._cd_cache.get(name)
        if cached is None or cached[0] != anchor:
            cached = (anchor, hold_s(self.driver, name, base))
            self._cd_cache[name] = cached
        return cached[1]

    def _expected_post_hold_tail(self, held_s: float, kb_cfg: dict) -> float:
        """在不消耗随机数的情况下估算松键后至少需等待的后摇安全尾窗时长。"""
        period = self.recovery_s()
        safe_cfg = float(kb_cfg.get('post_hold_turn_safe_s', 0.82))
        if period <= 0 or safe_cfg <= 0.0:
            return 0.0
        hold_min_s = float(kb_cfg.get('post_hold_min_s', 0.30))
        min_trigger = min(period, hold_min_s) if hold_min_s > 0 else period
        if not (held_s >= min_trigger or self._pending_cast_chained):
            return 0.0
        holds = getattr(self.driver, 'holds', None)
        rng = getattr(holds, 'ranges', None)
        extra_min = (
            float(rng['post_hold_turn_extra'][0]) / 1000.0
            if isinstance(rng, dict) and 'post_hold_turn_extra' in rng
            else max(0.0, safe_cfg - period)
        )
        return period + max(0.0, extra_min)

    def _post_hold_remaining(self, now: float, kb_cfg: dict) -> float:
        """计算施法后摇未满前不宜转身的安全尾窗剩余时间；若松键后已瞬移取消后摇则返回 0。"""
        period = self.recovery_s()
        if period <= 0 or self.released_at is None:
            return 0.0
        last_tp = getattr(self.driver, 'last_teleport_at', None)
        if last_tp is not None and last_tp >= self.released_at:
            return 0.0
        safe_cfg = float(kb_cfg.get('post_hold_turn_safe_s', 0.82))
        if safe_cfg <= 0.0:
            return 0.0
        hold_min_s = float(kb_cfg.get('post_hold_min_s', 0.30))
        min_trigger = min(period, hold_min_s) if hold_min_s > 0 else period
        if not (self._last_hold_s >= min_trigger or self._last_cast_chained):
            return 0.0
        if self._kb_post_hold_safe is None or self._kb_post_hold_safe[0] != self.released_at:
            extra_default = max(0.0, safe_cfg - period)
            extra = hold_s(self.driver, 'post_hold_turn_extra', extra_default)
            self._kb_post_hold_safe = (self.released_at, period + extra)
        return max(0.0, self.released_at + self._kb_post_hold_safe[1] - now)

    def _turn_pre_wait(self, target_facing: str, now: float, kb_cfg: dict, post_hold_rem: float = 0.0) -> float:
        """汇总转身前需非阻塞等待的时间（移动锁、施法后摇尾窗、反向松键间隙、瞬移落点间隙）。"""
        rem_fn = getattr(self.driver, 'movement_hold_remaining', None)
        pre_wait = max(float(rem_fn()) if callable(rem_fn) else 0.0, post_hold_rem)
        last_dir_up = getattr(self.driver, 'last_dir_up_at', None)
        last_dir_key = getattr(self.driver, 'last_dir_key', None)
        if last_dir_up is not None and last_dir_key != target_facing:
            if self._kb_move_gap is None or self._kb_move_gap[0] != last_dir_up:
                self._kb_move_gap = (
                    last_dir_up,
                    hold_s(self.driver, 'turn_after_move', float(kb_cfg.get('turn_after_move_ms', 115.0)) / 1000),
                )
            pre_wait = max(pre_wait, last_dir_up + self._kb_move_gap[1] - now)
        last_tp = getattr(self.driver, 'last_teleport_at', None)
        if last_tp is not None:
            if self._kb_tp_gap is None or self._kb_tp_gap[0] != last_tp:
                self._kb_tp_gap = (
                    last_tp,
                    hold_s(self.driver, 'turn_after_teleport', float(kb_cfg.get('turn_after_teleport_ms', 165.0)) / 1000),
                )
            pre_wait = max(pre_wait, last_tp + self._kb_tp_gap[1] - now)
        return pre_wait

    def _execute_turn(self, target_facing: str, now: float, kb_cfg: dict, *,
                      post_hold_rem: float = 0.0, mark_kb_turn: bool = False) -> str:
        """统一执行拟人化转身：非阻塞前等 → 落地核对 → facing 点按 → turn_to_cast 间隙。"""
        pre_wait = self._turn_pre_wait(target_facing, now, kb_cfg, post_hold_rem=post_hold_rem)
        if pre_wait > 0:
            # 非阻塞排队等待，防止长等期间超过 GroundMonitor 0.5s 过期窗口并触发误判取消
            until = now + pre_wait
            self._repress_ready_at = max(self._repress_ready_at, until)
            self.repress_ready_at = max(self.repress_ready_at or 0.0, until)
            return 'wait'
        if self.ground_guard is not None and not self.ground_guard():
            return 'not_grounded'

        self.driver.key_down(target_facing)
        try:
            if self.wait(hold_s(self.driver, 'facing', self.cfg['combat']['facing_tap_ms'] / 1000)):
                return 'cancelled'
        finally:
            self.driver.key_up(target_facing)
        if mark_kb_turn:
            self._last_kb_turn_at = self.clock()
            self._kb_skip_decision = None
        turn_gap = hold_s(self.driver, 'turn_to_cast', float(kb_cfg.get('turn_to_cast_ms', 80.0)) / 1000)
        if turn_gap > 0 and self.wait(turn_gap):
            return 'cancelled'
        return 'ok'

    def _prepare_kb_facing(self, skill, direction, perception, pose, candidates, platform_context):
        """对 needs_facing=False 技能在静止起手时按击退/吸引物理选朝向；被取消返回 None。"""
        if skill['needs_facing'] or direction is not None or not candidates:
            return {}
        kb_cfg = (self.cfg.get('combat') or {}).get('knockback_facing') or {}
        if not kb_cfg.get('enabled', False):
            return {}
        current = effective_facing(perception, self.driver.facing)
        decision = choose_knockback_facing(
            candidates, pose, skill, current, kb_cfg,
            platform=platform_context, now=(perception or {}).get('timestamp'),
        )
        if not decision.should_turn:
            return {'facing': current, 'kb_turn': False,
                    'kb_reason': decision.reason, 'kb_penalties': decision.penalties}
        now = self.clock()
        is_col = decision.reason in ('avoid_collision', 'mixed')
        post_hold_rem = None
        if self._last_kb_turn_at is not None:
            cooldown = self._cached_cooldown(
                'kb_collision_cooldown' if is_col else 'kb_turn_cooldown',
                self._last_kb_turn_at,
                float(kb_cfg.get(
                    'avoid_collision_cooldown_s' if is_col else 'turn_cooldown_s',
                    0.8 if is_col else 2.2,
                )),
            )
            if now - self._last_kb_turn_at < cooldown:
                if is_col:
                    post_hold_rem = self._post_hold_remaining(now, kb_cfg)
                    pre_wait = self._turn_pre_wait(decision.facing, now, kb_cfg, post_hold_rem=post_hold_rem)
                else:
                    pre_wait = 0.0
                if pre_wait <= 0.0 or (now + pre_wait) - self._last_kb_turn_at < cooldown:
                    return {'facing': current, 'kb_turn': False, 'kb_reason': 'cooldown',
                            'kb_penalties': decision.penalties}
        if post_hold_rem is None:
            post_hold_rem = self._post_hold_remaining(now, kb_cfg)
        if post_hold_rem > 0 and decision.reason == 'pull_far':
            return {'facing': current, 'kb_turn': False, 'kb_reason': 'post_hold_recovery',
                    'kb_penalties': decision.penalties}
        skip_prob = float(kb_cfg.get('pull_far_skip_prob', 0.18))
        last_dir_up = getattr(self.driver, 'last_dir_up_at', None)
        last_tp = getattr(self.driver, 'last_teleport_at', None)
        if decision.reason == 'pull_far' and skip_prob > 0:
            epoch = (self.released_at, last_dir_up, last_tp, self._last_kb_turn_at)
            if self._kb_skip_decision is None or self._kb_skip_decision[0] != epoch:
                self._kb_skip_decision = (epoch, self._kb_rng.random() < skip_prob)
            if self._kb_skip_decision[1]:
                return {'facing': current, 'kb_turn': False, 'kb_reason': 'human_skip',
                        'kb_penalties': decision.penalties}

        status = self._execute_turn(decision.facing, now, kb_cfg, post_hold_rem=post_hold_rem, mark_kb_turn=True)
        if status == 'cancelled':
            return None
        if status == 'wait':
            return {'wait': True}
        if status == 'not_grounded':
            return {'not_grounded': True}
        return {'facing': decision.facing, 'kb_turn': True,
                'kb_reason': decision.reason, 'kb_penalties': decision.penalties}

    def _cast(self, perception, direction=None, platform_context=None):
        if not can_attack(perception):
            return {'ok': False, 'reason': 'player_not_grounded'}
        from src.common.skills import hit_bounds, intersects, perception_inset
        inset = perception_inset(perception)
        if inset is None:
            return {'ok': False, 'reason': 'position_uncertain'}
        mobs = [m for m in attack_targets(perception, self.cfg) if m.get('in_range')]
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
                    m for m in attack_targets(perception, self.cfg)
                    if intersects(m.get('world_bbox'), bounds, pose['x'], pose['feet_y'],
                                  m.get('min_overlap_area', 0))]
            current = effective_facing(perception, self.driver.facing)
            facing = max(directions, key=lambda d: (min(len(choices[d]), int(skill['mob_count'])),
                                                    -min((abs(m['world'][0]-pose['x']) for m in choices[d]), default=float('inf')),
                                                    -min((m['track_id'] for m in choices[d]), default=float('inf')),
                                                    d == current))
            mobs = sorted(choices[facing], key=lambda m: (abs(m['world'][0]-pose['x']), m['track_id']))
            if not mobs:
                return {'ok': False, 'reason': 'no_target_or_cooldown'}
            if direction is None and facing != current:
                kb_cfg = (self.cfg.get('combat') or {}).get('knockback_facing') or {}
                now = self.clock()
                post_hold_rem = self._post_hold_remaining(now, kb_cfg)
                status = self._execute_turn(facing, now, kb_cfg, post_hold_rem=post_hold_rem, mark_kb_turn=False)
                if status == 'cancelled':
                    return {'ok': False, 'reason': 'cancelled'}
                if status == 'wait':
                    return {'ok': False, 'reason': 'turn_wait'}
                if status == 'not_grounded':
                    return {'ok': False, 'reason': 'player_not_grounded'}
        candidates = mobs[:int(skill['mob_count'])]
        kb_meta = self._prepare_kb_facing(skill, direction, perception, pose, candidates, platform_context)
        if kb_meta is None:
            return {'ok': False, 'reason': 'cancelled'}
        if kb_meta.get('wait'):
            return {'ok': False, 'reason': 'kb_turn_wait'}
        if kb_meta.get('not_grounded'):
            return {'ok': False, 'reason': 'player_not_grounded'}
        key = skill['key']
        # M4 发布的 Pose 可能比 M3 最新定位慢一帧，按键前再次确认落地。
        if self.ground_guard is not None and not self.ground_guard():
            return {'ok': False, 'reason': 'player_not_grounded'}
        cast_now = self.clock()
        period = self.recovery_s()
        last_tp = getattr(self.driver, 'last_teleport_at', None)
        prev_in_recovery = (
            self.released_at is not None and period > 0
            and (last_tp is None or last_tp < self.released_at)
            and 0.0 <= (cast_now - self.released_at) < period
        )
        after_tp = (last_tp is not None and 0.0 <= (cast_now - last_tp) < 0.35)
        self.driver.key_down(key)
        self.last_cast_time = self.clock()
        if self.hold_mode:
            self._held_key, self._held_skill = key, self.skill_name
            self._held_since = self.last_cast_time
            self._pending_cast_chained = bool(prev_in_recovery or after_tp)
            self._min_hold_s = hold_s(self.driver, 'attack_min', 0.0)
            self.repress_ready_at = None
            try:
                if self.on_cast is not None:
                    self.on_cast()
            except BaseException:
                self.release()
                raise
            return {'ok': True, 'cast_time': self.last_cast_time, 'input_mode': 'hold',
                    'track_ids': [m['track_id'] for m in candidates], **_react_fields(react), **kb_meta}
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
                'track_ids': [m['track_id'] for m in candidates], **_react_fields(react), **kb_meta}
