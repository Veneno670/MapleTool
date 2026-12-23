"""怪物轨迹记录（docs/backlog/MOB_CHASE.md 阶段 0）：每个识别帧一条，供离线验证追怪。"""
from types import SimpleNamespace as NS

from src.perception.engine import MOB_TRACK_COLUMNS, PerceptionLoop, PerceptionSnapshot, _mob_track_record


def _mob(track_id, last_seen, world=(120.04, -397.0), **extra):
    values = dict(track_id=track_id, mob_id='0100101', world=world, world_bbox=(90.04, -440.0, 60.0, 43.0),
                  velocity=(-35.26, 0.0), action='move', last_seen=last_seen, attack_ready=True,
                  killed_by_hp=False, score=0.91234, bbox=(600.0, 300.0, 60.0, 43.0), first_seen=8.0)
    values.update(extra)
    return NS(**values)


def _observation(ts=10.):
    pose = NS(ok=True, x=-72.04, feet_y=-397.0, raw_x=-64.0, raw_y=-433.5, platform_id=18, rope_id=None)
    return NS(packet=NS(frame_id=7, timestamp=ts), pose=pose, keys={'left'}, facing='left',
              context=NS(brief=lambda: {'mode': 'stationary', 'session': 1, 'anchor': None}))


def _snapshot(mobs):
    return NS(mobs=mobs, attack=NS(in_range=(3,), box_world=(-242.0, -467.0, 340.0, 140.0)), fresh_s=.5,
              self_obs=NS(position='visual', feet_world=(-72.0, -397.0), feet_screen=(683.0, 420.0),
                          identity='locked', evidence='strong'),
              projection_source='visual')


def test_record_has_pose_and_one_row_per_mob():
    mobs = (_mob(3, 10.), _mob(4, 9.2, world=None, world_bbox=None, first_seen=None, action='hit1'))
    record = _mob_track_record(_snapshot(mobs), _observation())
    assert record['frame_id'] == 7 and record['timestamp'] == 10.
    assert record['pose'] == {'ok': True, 'x': -72.0, 'feet_y': -397.0, 'raw': [-64.0, -433.5],
                              'platform': 18, 'rope': None}
    assert record['keys'] == ['left'] and record['attack_box_world'] == [-242.0, -467.0, 340.0, 140.0]
    rows = [dict(zip(MOB_TRACK_COLUMNS, row)) for row in record['mobs']]
    assert all(len(row) == len(MOB_TRACK_COLUMNS) for row in record['mobs'])
    assert rows[0] == {'track_id': 3, 'mob_id': '0100101', 'world_x': 120.0, 'world_feet_y': -397.0,
                       'world_bbox': [90.0, -440.0, 60.0, 43.0], 'velocity': [-35.3, 0.0], 'action': 'move',
                       'seen_age_s': 0.0, 'fresh': True, 'in_range': True, 'attack_ready': True,
                       'killed_by_hp': False, 'score': 0.912, 'bbox': [600.0, 300.0, 60.0, 43.0],
                       'first_seen_age_s': 2.0, 'raw_action': 'move', 'hp_empty': False, 'die_vanished': False}
    assert rows[1]['world_x'] is None and rows[1]['world_bbox'] is None and rows[1]['first_seen_age_s'] is None
    assert rows[1]['seen_age_s'] == 0.8 and rows[1]['fresh'] is False and rows[1]['in_range'] is False


class _Diagnostics:
    def __init__(self):
        self.offers = []

    def due(self, stream, key=None, *, detail=False):
        return False        # 普通感知记录被限频跳过时，轨迹记录仍要写

    def offer(self, kind, data):
        self.offers.append((kind, data))


def _loop(enabled):
    observation = _observation()
    fake = _snapshot((_mob(3, 10.),))
    snapshot = PerceptionSnapshot(observation=observation, self_obs=fake.self_obs, mobs=fake.mobs,
                                  attack=fake.attack, processing_ms=1., error='', fresh_s=.5, stale_s=.5,
                                  projection_source='visual')
    loop = PerceptionLoop(NS(latest=observation), NS(process=lambda obs, detect_mobs: snapshot))
    loop.diagnostics, loop.mob_tracks = _Diagnostics(), enabled
    return loop


def test_loop_writes_tracks_only_on_detection_frames_when_enabled():
    loop = _loop(True)
    loop._process_latest(0.)                                 # 首帧到期识别
    assert [kind for kind, _ in loop.diagnostics.offers] == ['mob_tracks']
    loop._detection_due = float('inf')                       # 下一帧只跟踪不识别
    loop.observations.latest = _observation(11.)
    loop._process_latest(1.)
    assert len(loop.diagnostics.offers) == 1

    off = _loop(False)
    off._process_latest(0.)
    assert off.diagnostics.offers == []


class _AllDue(_Diagnostics):
    def due(self, stream, key=None, *, detail=False):
        return True


def test_perception_record_carries_published_pose_and_camera_world():
    """11-18 实测要用：逐帧记录里有定位实际发布的位姿（平台 / 绳 / 是否视觉）和镜头世界坐标。"""
    from src.player.contract import SelfObservation
    observation = _observation()
    observation.packet.backend = 'wgc'
    observation.context.mode = 'stationary'
    me = SelfObservation(10., 7, 'locked', True, 'strong', 'visual', feet_screen=(683., 420.),
                         feet_world=(-62., -399.), error_screen=(0., 0.), world_camera=(-62., -399.))
    fake = _snapshot(())
    snapshot = PerceptionSnapshot(observation=observation, self_obs=me, mobs=(), attack=fake.attack,
                                  processing_ms=1., error='', fresh_s=.5, stale_s=.5, projection_source='visual')
    published = NS(t=10., x=-62.04, platform_id=18, rope_id=None, visual=True, visual_y=-399.0)
    engine = NS(process=lambda obs, detect_mobs: snapshot, last_published=published)
    observation.pose.brief = lambda: {'ok': True, 'x': -72.0}
    loop = PerceptionLoop(NS(latest=observation), engine)
    loop.diagnostics, loop.mob_tracks = _AllDue(), False
    loop._process_latest(0.)
    (kind, record), = [o for o in loop.diagnostics.offers if o[0] == 'perception']
    assert record['published'] == {'t': 10., 'x': -62.0, 'platform': 18, 'rope': None, 'visual': True, 'visual_y': -399.0}
    assert record['self']['world_camera'] == [-62., -399.]
