"""刷新点无损连续帧：给“淡入期间认出怪物”做离线验证的素材（tools/spawn_fade）。

每个识别帧按当前投影把地图上的刷新点换算到屏幕，裁出刷新点附近一块（往上留出起跳高度）存进该点的
内存环形缓存。跟踪器第一次给出某条新轨迹、而它就在某个刷新点上时，认为这里刚刷出一只怪：把认出之前
``pre_s`` 秒和之后 ``post_s`` 秒的小图写成无损 PNG 序列，附 meta.json（时间、裁图原点、附近怪物框）。
写盘在单个后台线程；单次运行限量，目录超限删最旧。
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import shutil
import threading

from src.common.images import save_png

log = logging.getLogger(__name__)

IDLE_MODES = ('idle', 'paused')


def spawn_points(map_doc) -> list[tuple[float, float, str]]:
    """地图 life 里的怪物刷新点：(x, 落脚高度 cy, 怪物 ID)。"""
    points = []
    for life in (map_doc or {}).get('life', []):
        if life.get('type') != 'm':
            continue
        try:
            points.append((float(life['x']), float(life.get('cy', life.get('y'))), str(life['id']).zfill(7)))
        except (KeyError, TypeError, ValueError):
            continue
    return points


class SpawnCapture:
    def __init__(self, directory, points_provider, *, pre_s=1.5, post_s=0.5, half_width=100, above=200, below=40,
                 match_px=(60., 40.), max_per_run=80, limit_bytes=300*2**20):
        self.directory = Path(directory)
        self.points_provider = points_provider
        self.pre_s, self.post_s = float(pre_s), float(post_s)
        self.half_width, self.above, self.below = int(half_width), int(above), int(below)
        self.match_px = tuple(float(v) for v in match_px)
        self.max_per_run = int(max_per_run)
        self.limit_bytes = int(limit_bytes)
        self._lock = threading.Lock()
        self._pool = None
        self._pending = None
        self._buffers: dict[int, deque] = {}
        self._active: list[dict] = []
        self._seen: set[int] = set()
        self._points_key = None
        self._points: list = []
        self.saved = self.suppressed = 0

    def _refresh_points(self):
        points = tuple(self.points_provider() or ())
        if points != self._points_key:
            self._points_key, self._points = points, list(points)
            self._buffers.clear()
            self._active.clear()

    def observe(self, image, ts, projection, mobs, *, mode, frame_id=None, feet_screen=None):
        """每个识别帧调用一次。projection 为 None（人物位置不可用）时该帧不存。"""
        with self._lock:
            if mode in IDLE_MODES:
                self._buffers.clear()
                self._active.clear()
                return 0
            self._refresh_points()
            rows = [[m.track_id, m.mob_id, m.action, [round(float(v), 1) for v in m.bbox], m.last_seen == ts]
                    for m in mobs if m.bbox is not None]
            if projection is not None:
                height, width = image.shape[:2]
                for index, (x, y, _) in enumerate(self._points):
                    sx, sy = projection.to_screen((x, y))
                    x0, y0 = int(round(sx)) - self.half_width, int(round(sy)) - self.above
                    x1, y1 = x0 + 2*self.half_width, int(round(sy)) + self.below
                    buffer = self._buffers.setdefault(index, deque())
                    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
                        buffer.clear()
                        continue
                    near = [r for r in rows if x0 <= r[3][0] + r[3][2]/2 <= x1 and y0 <= r[3][1] + r[3][3] <= y1 + 20]
                    item = {'ts': ts, 'frame_id': frame_id, 'origin': [x0, y0], 'crop': image[y0:y1, x0:x1, :3].copy(),
                            'mobs': near, 'feet': None if feet_screen is None else [round(float(v), 1) for v in feet_screen]}
                    buffer.append(item)
                    while buffer and ts - buffer[0]['ts'] > self.pre_s:
                        buffer.popleft()
                    for event in self._active:
                        if event['index'] == index:
                            event['frames'].append(item)
            started = self._trigger(ts, mobs)
            self._flush(ts)
            return started

    def _trigger(self, ts, mobs):
        started = 0
        for mob in mobs:
            if mob.track_id in self._seen or mob.last_seen != ts or mob.world is None \
                    or str(mob.action).startswith('die'):
                continue
            self._seen.add(mob.track_id)
            if len(self._seen) > 4096:
                self._seen = set(sorted(self._seen)[-2048:])
            wx, wy = mob.world
            best = min(range(len(self._points)), default=None,
                       key=lambda i: abs(self._points[i][0]-wx) + abs(self._points[i][1]-wy))
            if best is None:
                continue
            px, py, mob_id = self._points[best]
            if abs(px - wx) > self.match_px[0] or abs(py - wy) > self.match_px[1]:
                continue
            if any(event['index'] == best for event in self._active) or not self._buffers.get(best):
                continue
            if self.saved + len(self._active) >= self.max_per_run:
                self.suppressed += 1
                continue
            self._active.append({'index': best, 'point': [px, py], 'spawn_mob_id': mob_id, 'track_id': mob.track_id,
                                 'mob_id': mob.mob_id, 'first_seen': ts, 'first_action': mob.action,
                                 'world': [round(wx, 1), round(wy, 1)], 'bbox': [round(float(v), 1) for v in mob.bbox],
                                 'frames': list(self._buffers[best])})
            started += 1
        return started

    def _flush(self, ts):
        for event in [e for e in self._active if ts - e['first_seen'] >= self.post_s]:
            self._active.remove(event)
            self.saved += 1
            try:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='SpawnCapture')
                self._pending = self._pool.submit(self._persist, event, self.saved)
            except RuntimeError:
                return

    def _persist(self, event, number):
        try:
            folder = self.directory/f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{number:03d}-p{event['index']}"
            folder.mkdir(parents=True, exist_ok=True)
            frames = []
            for i, item in enumerate(event['frames']):
                save_png(folder/f'{i:03d}.png', item['crop'])
                frames.append({'file': f'{i:03d}.png', 'ts': item['ts'], 'dt': round(item['ts'] - event['first_seen'], 4),
                               'frame_id': item['frame_id'], 'origin': item['origin'], 'mobs': item['mobs'], 'feet': item['feet']})
            meta = {k: v for k, v in event.items() if k != 'frames'}
            meta.update({'saved_at': datetime.now().isoformat(timespec='milliseconds'),
                         'crop': {'half_width': self.half_width, 'above': self.above, 'below': self.below},
                         'frames': frames})
            (folder/'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
            self._prune()
        except Exception:
            log.exception('保存刷新画面失败')

    def _prune(self):
        folders = sorted(p for p in self.directory.iterdir() if p.is_dir())
        sizes = {p: sum(f.stat().st_size for f in p.iterdir() if f.is_file()) for p in folders}
        total = sum(sizes.values())
        for folder in folders:
            if total <= self.limit_bytes:
                break
            shutil.rmtree(folder, ignore_errors=True)
            total -= sizes[folder]

    def status(self):
        return {'saved': self.saved, 'suppressed': self.suppressed, 'directory': str(self.directory)}

    def flush(self, timeout=5.):
        pending = self._pending
        return pending is None or not wait([pending], timeout).not_done

    def close(self, timeout=10.):
        done = self.flush(timeout)
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False)
        return done


def from_config(runtime, cfg, points_provider):
    section = (cfg.get('diagnostics') or {}).get('spawn_capture') or {}
    if not section.get('enabled', False):
        return None
    return SpawnCapture(Path(runtime)/'shots'/'spawn_seq', points_provider,
                        pre_s=section.get('pre_s', 1.5), post_s=section.get('post_s', 0.5),
                        max_per_run=section.get('max_per_run', 80),
                        limit_bytes=int(float(section.get('limit_mb', 300))*2**20))
