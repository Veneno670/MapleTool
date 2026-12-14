"""Replay immutable recorded frames through fresh localizer and perception instances."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

import cv2
import numpy as np

from src.common.config import ROOT, load_config
from src.review.archive import check_cancel, number, read_json


@dataclass(frozen=True)
class Frame:
    file: Path
    t: float
    fid: int
    keys: tuple = ()
    facing: str = ''
    context: dict | None = None
    pose: dict | None = None


def child(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('帧路径越出数据集目录')
    return path


def json_lines(path):
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            yield json.loads(line)


def dataset(directory, cancel=None):
    index = child(directory, 'index.jsonl')
    material = child(directory, 'frames.jsonl')
    if index.exists():
        source = json_lines(index)
    elif material.exists():
        source = (dict(r, timestamp=r['ts'], frame_id=r['i'], file=f"frames/{r['i']:06d}.jpg")
                  for r in json_lines(material))
    else:
        meta = read_json(child(directory, 'meta.json'))
        events = sorted(meta.get('key_events', []), key=lambda e:e['t'])
        keys, i = set(), 0
        for r in meta.get('frames', []):
            check_cancel(cancel)
            while i < len(events) and events[i]['t'] <= r['t']:
                event = events[i]
                (keys.add if event['down'] else keys.discard)(event['key'])
                i += 1
            yield Frame(child(directory, Path('frames')/r['file']), r['t'], r['frame_id'], tuple(sorted(keys)))
        return
    for r in source:
        check_cancel(cancel)
        yield Frame(child(directory, r['file']), r['timestamp'], r['frame_id'],
                    tuple(r.get('keys', [])), r.get('facing', ''), r.get('context'), r.get('pose'))


class Vision:
    """No driver, listeners, realtime loop, or shared learned-template cache."""
    def __init__(self, map_id):
        from src.topology.builder import Physics, BuildParams, build_graph, load_map
        from src.world.localizer import Localizer
        from src.perception.engine import PerceptionEngine
        if not re.fullmatch(r'[0-9]{1,12}', map_id):
            raise ValueError('请选择有效地图')
        cfg = load_config()
        cfg['bot']['map_id'] = map_id
        folder = ROOT/'data/maps'/map_id
        doc = load_map(folder/'map.json')
        graph = build_graph(doc, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
        self.loc = Localizer(folder, graph, cfg)
        mobs = sorted({str(x['id']).zfill(7) for x in doc.get('life', []) if x.get('type') == 'm'})
        self.engine = PerceptionEngine(ROOT/'data/templates', mobs, cfg, persist_player_cache=False)
        self.engine.on_self_observation = self.loc.apply_visual
        self.keys = set()
        self.facing = 'right'

    def process(self, frame, image):
        from src.capture.capture import FramePacket
        from src.perception.observation import FrameObservation
        from src.player.contract import TrackingContext
        keys = set(frame.keys)
        for key in sorted(self.keys ^ keys):
            (self.keys.add if key in keys else self.keys.discard)(key)
            self.loc.on_key(key, key in keys, frame.t, self.keys)
        if frame.facing:
            self.facing = frame.facing
        elif len(keys & {'left', 'right'}) == 1:
            self.facing = next(iter(keys & {'left', 'right'}))
        ctx = frame.context or {}
        anchor = ctx.get('anchor')
        context = TrackingContext(ctx.get('mode', 'patrol'), ctx.get('session', 1),
                                  tuple(anchor) if anchor else None)
        pose = self.loc.update(image, frame.t)
        image.setflags(write=False)
        obs = FrameObservation(FramePacket(image, frame.t, frame.fid, 'offline'), pose,
                               frozenset(keys), self.facing, context)
        return self.engine.process(obs)

    def close(self):
        self.engine.close()


class Replay:
    """All calls (including close) run serially in the same worker."""
    def __init__(self, source, cancel=None):
        self.source = source = Path(source)
        self.video = self.vision = None
        self.next_video = self.next_vision = 0
        self.map_id = None
        self.synthetic = False
        if source.is_dir():
            self.frames = list(dataset(source, cancel))
            seen = set()
            previous = None
            for f in self.frames:
                if not number(f.t) or (previous is not None and f.t <= previous):
                    raise ValueError('帧时间无效或未递增')
                if type(f.fid) is not int or f.fid in seen:
                    raise ValueError('帧号无效或重复')
                seen.add(f.fid)
                previous = f.t
            self.count = len(self.frames)
        elif source.suffix.lower() in ('.avi', '.mp4', '.mkv'):
            self.video = cv2.VideoCapture(str(source))
            self.count = int(self.video.get(cv2.CAP_PROP_FRAME_COUNT))
            self.fps = self.video.get(cv2.CAP_PROP_FPS)
            if not number(self.fps) or self.fps <= 0:
                self.fps = 25.
            self.synthetic = True
        elif source.suffix.lower() in ('.png', '.jpg', '.jpeg'):
            self.frames = [Frame(source, 0., 0)]
            self.synthetic = True
            self.count = 1
            # StopSnapshot stores the exact frame identity in a same-name JSON sidecar.
            sidecar = source.with_suffix('.json')
            if sidecar.is_file() and not sidecar.is_symlink():
                try:
                    meta = read_json(sidecar)
                    ts, fid = meta.get('frame_timestamp'), meta.get('frame_id')
                    if (number(ts) and type(fid) is int
                            and Path(str(meta.get('image_path'))).name == source.name):
                        self.frames = [Frame(source, ts, fid)]
                        self.synthetic = False
                except (ValueError, OSError):
                    pass
        else:
            raise ValueError('请选择帧目录、截图或录像')
        if self.count <= 0:
            self.close()
            raise ValueError('没有可读帧')

    def frame(self, i):
        if not 0 <= i < self.count:
            raise IndexError(i)
        return Frame(self.source, i/self.fps, i) if self.video is not None else self.frames[i]

    def raw(self, i):
        frame = self.frame(i)
        if self.video is not None:
            if i != self.next_video and not self.video.set(cv2.CAP_PROP_POS_FRAMES, i):
                raise ValueError('录像无法定位指定帧')
            ok, image = self.video.read()
            self.next_video = i+1 if ok else -1
            if not ok:
                raise ValueError(f'录像第 {i+1} 帧无法解码')
        else:
            data = np.fromfile(frame.file, np.uint8)
            image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
        if image is None:
            raise ValueError(f'第 {i+1} 帧缺失或损坏')
        return image

    def render(self, i, map_id=None, cancel=None, progress=None):
        check_cancel(cancel)
        f = self.frame(i)
        title = f'{i+1} / {self.count}   ·   帧 {f.fid}   ·   +{f.t-self.frame(0).t:.3f} 秒'
        if self.synthetic:
            title += '   ·   合成时间'
        if not map_id:
            if f.pose:
                title += f"   ·   原记录 P{f.pose.get('platform')}  X {f.pose.get('x')}  Y {f.pose.get('feet_y')}"
            return self.raw(i), title
        if self.vision is None or self.map_id != map_id or i < self.next_vision:
            self.reset()
            self.map_id = map_id
        first = self.next_vision
        try:
            for j in range(first, i+1):
                check_cancel(cancel)
                image = self.raw(j)
                if image.shape[:2] != (768, 1366):
                    raise ValueError('重算需要 1366×768 完整客户区，裁剪素材只能查看原图')
                if self.vision is None:
                    self.vision = Vision(map_id)
                    check_cancel(cancel)
                snap = self.vision.process(self.frame(j), image)
                self.next_vision = j+1
                if progress:
                    progress((j+1-first)*100//(i+1-first))
            info = snap.brief(now=f.t)
            pose = self.vision.loc.latest
            if pose is None or pose.t != f.t:
                pose = snap.observation.pose
            platform = f'P{pose.platform_id}' if pose.platform_id is not None else '未知平台'
            state = {'visual':'可见', 'estimated':'估算', 'unusable':'位置不可用'}.get(
                info['self']['position'], info['self']['position'])
            title += f"   ·   重算 {platform}   ·   人物 {state}   ·   怪物 {len(info['mobs'])}"
            detail = snap.error or '、'.join(map(str, snap.warnings))
            return snap.overlay(now=f.t), title + ('   ·   '+detail if detail else '')
        except Exception:
            self.reset()
            raise

    def reset(self):
        if self.vision:
            self.vision.close()
        self.vision = None
        self.next_vision = 0

    def close(self):
        self.reset()
        if self.video is not None:
            self.video.release()
            self.video = None
