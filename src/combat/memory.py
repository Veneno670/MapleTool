"""全图只读记忆与清怪债务；完整活动区证据和局部 site 清完分开。"""
from src.common.skills import selected_skill
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import math

from src.combat.targeting import coverage_at, finite_position, live_mobs, mob_platform
from src.combat.sites import valid_mob_id
from src.combat.view import merge_intervals, visible_fraction, visible_intervals


@dataclass
class SiteState:
    last_observed: float | None = None
    live_obs: int = 0
    live_now: int = 0
    last_live: float | None = None
    last_empty_since: float | None = None
    kills: int = 0
    last_kill: float | None = None
    visible_fraction: float = 0.


@dataclass
class SpawnState:
    last_cleared: float
    max_interval: float = 0.
    clear_count: int = 0
    kill_clear_count: int = 0
    observation_clear_count: int = 0
    confirmation_time_total: float = 0.
    pieces: deque = field(default_factory=lambda: deque(maxlen=256))
    candidate_since: float | None = None
    max_covered_fraction: float = 0.
    seen_live_count: int = 0


class MobMemory:
    def __init__(self, spawns, sites, graph, cfg, start):
        self.spawns, self.sites = list(spawns), list(sites)
        self.spawn_by_id, self.site_by_id = {p.id:p for p in spawns}, {s.id:s for s in sites}
        self.graph, self.cfg, self.start = graph, cfg, start
        self.site_states = {s.id: SiteState() for s in sites}
        self.spawn_states = {p.id: SpawnState(start) for p in spawns}
        self.events = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.tracks, self._killed = OrderedDict(), OrderedDict()
        self._last_timestamp = self._last_frame = self._last_now = None
        self._inside = False
        self._kill_floor = -1
        self._pose = {}

    def _break_empty(self, clear_zones=False):
        for state in self.site_states.values():
            state.last_empty_since = None
            state.visible_fraction = 0.
        self._inside = False
        if clear_zones:
            for state in self.spawn_states.values():
                state.pieces.clear()
                state.candidate_since = None

    def _site_for(self, pid, x):
        same = [s for s in self.sites if s.platform_id == pid]
        within = [s for s in same if s.window[0] <= x <= s.window[1]]
        return min(within or same, key=lambda s:(abs(s.anchor_x-x),s.id)).id if same else None

    def spawn_candidates(self, platform_id, x, mob_id=None):
        kind = valid_mob_id(mob_id)
        return frozenset(p.id for p in self.spawns
                         if p.platform_id == platform_id and p.zone[0] <= x <= p.zone[1]
                         and (kind is None or valid_mob_id(getattr(p, 'mob_id', None)) in (None, kind)))

    def _identity_evidence(self, track_id, record):
        return dict(session_start=self.start, track_id=track_id,
                    segment_start=record['segment_start'], spawn_id=record['spawn_id'],
                    spawn_candidates=sorted(record['spawn_candidates']),
                    unique_since=record['unique_since'], mob_id=record['mob_id'],
                    last_live=record['timestamp'], platform_id=record['platform_id'],
                    world=list(record['world']), invalid_reason=record['invalid_reason'])

    def _identity_event(self, kind, track_id, record, now, reason='', **details):
        self.events.append(dict(kind=kind, timestamp=now, reason=reason,
                                identity=self._identity_evidence(track_id, record), **details))

    def _invalidate_identity(self, track_id, record, now, reason):
        if record['identity_valid']:
            record['identity_valid'] = False
            record['spawn_id'] = None
            record['invalid_reason'] = reason
            self._identity_event('identity_invalidated', track_id, record, now, reason)

    def _break_identities(self, now, reason):
        for track_id, record in self.tracks.items():
            self._invalidate_identity(track_id, record, now, reason)

    def _supported_sites(self, mob, pid):
        x = mob['world'][0]
        result = []
        for site in self.site_by_id.values():
            if site.platform_id == pid:
                if site.window[0] <= x <= site.window[1]:
                    result.append(site.id)
                continue
            pids = getattr(site,'hittable_platforms',None)
            if pids is None:
                pids = {self.spawn_by_id[i].platform_id for i in site.hittable}
            if pid not in pids or not mob.get('world_bbox'):
                continue
            lo,hi = site.window
            # 只读站位几何；与 T2 的 10px 可打采样一致，实际框由 M4 提供。
            candidates = [max(lo,min(hi,x)),lo,hi]
            candidates.extend(lo+i*10 for i in range(1,math.ceil((hi-lo)/10)))
            platform = self.graph.platforms[site.platform_id]
            if any(coverage_at([mob],sx,platform.surface_y_at(sx),selected_skill(self.cfg),
                               self.cfg['combat']['attack_range_margin_px']) for sx in candidates):
                result.append(site.id)
        return result

    def _remember(self, mob, now):
        pid = mob_platform(mob, self.graph, self.cfg['combat']['platform_tolerance_px'])
        x,y = mob['world']
        if pid is None:
            # 拓扑归属失败时，只为记忆做活动区/高度兜底，绝不用作攻击依据。
            candidates = [p for p in self.spawns if p.zone[0] <= x <= p.zone[1]
                          and abs(p.cy-y) <= self.cfg['combat']['platform_tolerance_px']]
            pids = {p.platform_id for p in candidates}
            pid = next(iter(pids)) if len(pids) == 1 else None
        # 空区证据仍受所有种类活怪阻止；类型只用于死亡的出生身份关联。
        geometric = self.spawn_candidates(pid, x)
        candidates = self.spawn_candidates(pid, x, mob.get('mob_id'))
        kind = valid_mob_id(mob.get('mob_id'))
        previous = self.tracks.get(mob['track_id'])
        limit = max(3., self.cfg['view']['zone_confirm_s'])
        if previous and now-previous['timestamp'] > limit:
            self._invalidate_identity(mob['track_id'], previous, now, 'expired')
        elif previous and now-previous['timestamp'] > self.cfg['perception']['stale_s']:
            # 活体重新出现不能拼接旧段身份；死亡仍单独遵守原3秒关联契约。
            self._invalidate_identity(mob['track_id'], previous, now, 'observation_gap')
        continuous = bool(previous and previous['identity_valid'])
        conflict, reason = False, ''
        unique_since, segment_start = None, now
        if continuous:
            candidates &= previous['spawn_candidates']
            segment_start, unique_since = previous['segment_start'], previous['unique_since']
            conflict, reason = previous['identity_conflict'], previous['invalid_reason']
            if not conflict:
                if kind is not None and previous['mob_id'] is not None and kind != previous['mob_id']:
                    conflict, reason = True, 'type_changed'
                elif pid != previous['platform_id']:
                    conflict, reason = True, 'platform_changed'
                elif not candidates:
                    conflict, reason = True, 'empty_candidates'
            kind = kind or previous['mob_id']
        assigned = next(iter(candidates)) if len(candidates) == 1 and not conflict else None
        if assigned is not None and unique_since is None:
            unique_since = now
        sid = self._site_for(pid,x)
        supported = self._supported_sites(mob,pid)
        if sid is None and supported:
            sid = min(supported,key=lambda i:(self.site_by_id[i].platform_id != self._pose.get('platform'),
                                              abs(self.site_by_id[i].anchor_x-self._pose.get('x',x)),i))
        record = dict(timestamp=now, world=tuple(mob['world']), platform_id=pid,
                      site_id=sid, spawn_id=assigned, world_bbox=mob.get('world_bbox'),
                      supported_sites=supported, spawn_candidates=candidates, mob_id=kind,
                      segment_start=segment_start, unique_since=unique_since,
                      identity_valid=True, identity_conflict=conflict, invalid_reason=reason)
        self.tracks[mob['track_id']] = record
        # 只记录身份变化，不按每帧写全表；最终死亡事件附最近活体证据。
        if not continuous or any(record[k] != previous[k] for k in
                                 ('spawn_candidates', 'spawn_id', 'mob_id', 'identity_conflict')):
            event = 'identity_conflict' if conflict else 'identity_observed'
            self._identity_event(event, mob['track_id'], record, now, reason)
        self.tracks.move_to_end(mob['track_id'])
        while len(self.tracks) > 256:
            self.tracks.popitem(last=False)
        return pid, geometric

    def _clear_spawn(self, spawn_id, now, reason, site_id=None, identity=None):
        state = self.spawn_states[spawn_id]
        state.max_interval = max(state.max_interval, max(0., now-state.last_cleared))
        state.last_cleared = now
        state.clear_count += 1
        if reason == 'observed_empty':
            state.observation_clear_count += 1
            state.confirmation_time_total += max(0., now-(state.candidate_since if state.candidate_since is not None else now))
        else:
            state.kill_clear_count += 1
        event = dict(kind='spawn_cleared', spawn_id=spawn_id, site_id=site_id,
                     reason=reason, timestamp=now)
        if identity is not None:
            event['identity'] = identity
        self.events.append(event)
        state.pieces.clear()
        state.candidate_since = None

    def observe(self, perception, rect, now):
        p = perception or {}
        ts, frame = p.get('timestamp'), p.get('frame_id')
        fresh = (rect is not None and p.get('self',{}).get('position') in ('visual','estimated')
                 and p.get('pose',{}).get('ok')
                 and finite_position((p.get('pose',{}).get('x'),p.get('pose',{}).get('feet_y')))
                 and not p.get('stale',True) and not p.get('error') and isinstance(ts,(int,float))
                 and math.isfinite(ts) and math.isfinite(now)
                 and 0 <= now-ts <= self.cfg['perception']['stale_s'])
        valid = (fresh and (self._last_timestamp is None or ts > self._last_timestamp)
                 and (frame is None or frame != self._last_frame)
                 and (self._last_now is None or now >= self._last_now))
        if not valid:
            self._break_empty(clear_zones=True)
            # 同一新鲜帧的重复轮询不刷新身份时间；真正失效/回退帧切断关联。
            duplicate = (fresh and ts == self._last_timestamp
                         and (frame is None or frame == self._last_frame)
                         and self._last_now is not None and now >= self._last_now)
            if not duplicate:
                self._break_identities(now, 'invalid_observation')
            return
        if self._last_now is not None and now-self._last_now > self.cfg['perception']['stale_s']:
            self._break_empty()
        self._last_timestamp, self._last_frame, self._last_now = ts,frame,now
        self._pose = p['pose']
        # 活怪按轨迹去重；全平台数据保留，不能套用战斗拴绳过滤。
        mobs = {m['track_id']:m for m in live_mobs(p)}
        self._inside = any(m.get('in_range') for m in mobs.values())
        live_by_site, live_by_spawn = {}, set()
        for m in mobs.values():
            pid, candidates = self._remember(m,now)
            record = self.tracks[m['track_id']]
            for sid in record['supported_sites']:
                live_by_site.setdefault(sid,set()).add(m['track_id'])
            live_by_spawn.update(candidates)
        for sid, site in self.site_by_id.items():
            state = self.site_states[sid]
            surface = self.graph.platforms[site.platform_id].surface_y_at
            fraction = visible_fraction(*site.window,surface,rect,self.cfg)
            state.visible_fraction = fraction
            if fraction < self.cfg['view']['observe_min_fraction']:
                state.last_empty_since = None
                continue
            state.last_observed = now
            state.live_now = state.live_obs = len(live_by_site.get(sid,()))
            if state.live_now:
                state.last_live = now
                state.last_empty_since = None
            elif state.last_empty_since is None:
                state.last_empty_since = now
        # 死亡去重与 loop 的同源估计兼容：重复 on_kill 不会再次清债。
        for m in p.get('mobs',()):
            if isinstance(m.get('track_id'),int) and str(m.get('action','')).startswith('die') and finite_position(m.get('world')):
                self.on_kill(m['track_id'],tuple(m['world']),now, mob_id=m.get('mob_id'))
        window = self.cfg['view']['zone_confirm_s']
        for spawn_id, spawn in self.spawn_by_id.items():
            state = self.spawn_states[spawn_id]
            state.max_interval = max(state.max_interval,max(0.,now-state.last_cleared))
            if spawn_id in live_by_spawn:
                state.pieces.clear()
                state.candidate_since = None
                state.seen_live_count += 1
                continue
            while state.pieces and state.pieces[0][0] < now-window:
                state.pieces.popleft()
            surface = self.graph.platforms[spawn.platform_id].surface_y_at
            intervals = visible_intervals(*spawn.zone,surface,rect,self.cfg)
            if intervals and not state.pieces:
                state.candidate_since = now
            state.pieces.extend((now,a,b) for a,b in intervals)
            merged = merge_intervals([(a,b) for _,a,b in state.pieces])
            width = spawn.zone[1]-spawn.zone[0]
            fraction = sum(b-a for a,b in merged)/width if width > 0 else 0.
            state.max_covered_fraction = max(state.max_covered_fraction, min(1.,fraction))
            if fraction >= 1.-1e-9 and state.last_cleared != now:
                self._clear_spawn(spawn_id,now,'observed_empty')
        # 轨迹只需供短时死亡关联；长时间不观测不持有全会话身份表。
        for tid,record in list(self.tracks.items()):
            if now-record['timestamp'] > max(3., self.cfg['view']['zone_confirm_s']):
                self._invalidate_identity(tid, record, now, 'expired')
                del self.tracks[tid]

    def on_kill(self, track_id, world, now, mob_id=None):
        if track_id <= self._kill_floor or track_id in self._killed or not finite_position(world) or not math.isfinite(now):
            return
        self._killed[track_id] = now
        while len(self._killed) > 4096:
            expired,_ = self._killed.popitem(last=False)
            self._kill_floor = max(self._kill_floor,expired)
        record = self.tracks.get(track_id)
        if record is None:
            self.events.append(dict(kind='ambiguous_death', timestamp=now, track_id=track_id,
                                    reason='no_recent_live_track', session_start=self.start))
            return
        if not 0 <= now-record['timestamp'] <= max(3., self.cfg['view']['zone_confirm_s']):
            self._invalidate_identity(track_id, record, now, 'expired')
            return
        if not record['identity_valid']:
            self._identity_event('ambiguous_death', track_id, record, now, record['invalid_reason'])
            return
        kind = valid_mob_id(mob_id)
        origin = self.spawn_by_id.get(record['spawn_id'])
        origin_kind = valid_mob_id(getattr(origin, 'mob_id', None))
        death_pid = mob_platform(dict(world=world), self.graph, self.cfg['combat']['platform_tolerance_px'])
        conflict_reason = ''
        if kind is not None and any(k is not None and kind != k
                                    for k in (record['mob_id'], origin_kind)):
            conflict_reason = 'death_type_changed'
        elif death_pid is not None and record['platform_id'] is not None and death_pid != record['platform_id']:
            conflict_reason = 'death_platform_changed'
        elif origin is not None and not origin.zone[0] <= world[0] <= origin.zone[1]:
            conflict_reason = 'death_outside_origin_zone'
        if conflict_reason:
            record['identity_conflict'], record['spawn_id'] = True, None
            record['invalid_reason'] = conflict_reason
            self._identity_event('identity_conflict', track_id, record, now, conflict_reason,
                                 death_mob_id=kind, death_world=list(world))
        supported = record['supported_sites']
        current = [i for i in supported if self.site_by_id[i].platform_id == self._pose.get('platform')]
        sid = min(current,key=lambda i:(abs(self.site_by_id[i].anchor_x-self._pose.get('x',world[0])),i)) if current else record['site_id']
        if sid is not None:
            state = self.site_states[sid]
            state.kills += 1
            state.last_kill = now
        spawn_id = record['spawn_id']
        if spawn_id is not None:
            reason = 'local_kill' if self._pose.get('platform') == self.spawn_by_id[spawn_id].platform_id else 'cross_layer_kill'
            self._clear_spawn(spawn_id,now,reason,sid,self._identity_evidence(track_id,record))
        else:
            self._identity_event('ambiguous_death', track_id, record, now,
                                 record['invalid_reason'] or 'non_unique_origin')

    def expected(self, site_id, t):
        site, state = self.site_by_id[site_id], self.site_states[site_id]
        capacity = len(site.hittable)
        if state.last_observed is None:
            return capacity*self.cfg['spawn']['prior_fill']
        live = min(capacity,state.live_obs)
        tau = max(1e-6,self.cfg['spawn']['respawn_tau_s'])
        return live+(capacity-live)*(1-math.exp(-max(0.,t-state.last_observed)/tau))

    def debt_age(self, spawn_id, now):
        return max(0.,now-self.spawn_states[spawn_id].last_cleared)

    def site_clear(self, site_id, now):
        state = self.site_states[site_id]
        return bool(state.last_observed is not None and 0 <= now-state.last_observed <= self.cfg['perception']['stale_s']
                    and state.visible_fraction >= self.cfg['view']['observe_min_fraction']
                    and state.last_empty_since is not None and not self._inside
                    and now-state.last_empty_since >= self.cfg['sites']['clear_s'])
