"""定位异常时留存小地图证据，供离线复现黄点识别问题。

两类触发（只在会话进行中，待机/暂停不留）：
- yellow_missing：找到小地图框但没有黄点；
- dot_jump：黄点 x 基本不动却纵向跳走又跳回（10-31 定点 19/20 号平台在 y=56.5 与
  62.5 之间来回跳，落地确认凑不齐）。单向的真实下落不算。
每份证据是本帧小地图裁图 + 上一帧可信定位的裁图（对照）+ JSON 元数据。
``observe()`` 只裁小块图并入队，PNG 编码和写盘在单个后台线程完成；按原因限频、
按单次运行总数限量、按目录总字节清理最旧文件，不会因长时间丢失而刷满磁盘。
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import threading
import time

from src.common.images import save_png

log = logging.getLogger(__name__)

IDLE_MODES = ('idle', 'paused')
FALLBACK_BOX = (0, 0, 260, 200)    # 连小地图框都找不到时裁左上角，覆盖小地图搜索区


class MinimapEvidence:
    def __init__(self, directory, *, min_interval_s=1., max_per_run=400, limit_bytes=50*2**20,
                 margin_px=8, jump_px=4., still_px=1.5, jump_window_s=.5, reference_max_age_s=2.):
        self.directory = Path(directory)
        self.min_interval_s = float(min_interval_s)
        self.max_per_run = int(max_per_run)
        self.limit_bytes = int(limit_bytes)
        self.margin_px = int(margin_px)
        self.jump_px, self.still_px = float(jump_px), float(still_px)
        self.jump_window_s = float(jump_window_s)
        self.reference_max_age_s = float(reference_max_age_s)
        self._lock = threading.Lock()
        self._pool = None
        self._pending = None
        self._last_saved = {}
        self._last_good = None     # (timestamp, image, pose)：上一帧可信定位，用作对照
        self._history = []         # 最近约 1s 的可信黄点 (timestamp, dot_local, offset)
        self.saved = self.suppressed = 0

    def observe(self, image, pose, timestamp, *, mode, extra=None):
        """VisionLoop 每帧调用；只做判定和小块裁图，不碰磁盘。返回触发原因或 None。"""
        if mode in IDLE_MODES:
            self._last_good = None
            self._history = []
            return None
        reason = self._trigger(pose, timestamp)
        previous = self._last_good
        if pose.ok and pose.minimap is not None and pose.minimap.dot_local is not None:
            self._last_good = (timestamp, image, pose)
        if reason is None:
            return None
        with self._lock:
            if timestamp - self._last_saved.get(reason, -1e9) < self.min_interval_s:
                return None
            if self.saved >= self.max_per_run:
                self.suppressed += 1
                return None
            self._last_saved[reason] = timestamp
            self.saved += 1
            box = self._box(pose, image)
            crops = {'frame': self._crop(image, box)}
            meta = {'reason': reason, 'saved_at': datetime.now().isoformat(timespec='milliseconds'),
                    'timestamp': timestamp, 'mode': mode, 'crop_box': list(box),
                    'pose': pose.brief(), **(extra or {})}
            if previous is not None and timestamp - previous[0] <= self.reference_max_age_s:
                ref_box = self._box(previous[2], previous[1])
                crops['reference'] = self._crop(previous[1], ref_box)
                meta.update(reference_age_s=round(timestamp-previous[0], 3),
                            reference_crop_box=list(ref_box), reference_pose=previous[2].brief())
            # Windows 时钟分辨率约 1~15ms，连发时只靠时间会重名覆盖，加本次运行序号
            name = f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{self.saved:04d}-{reason}"
            try:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='MinimapEvidence')
                self._pending = self._pool.submit(self._persist, name, crops, meta)
            except RuntimeError:   # 已关闭
                return None
        return reason

    def _trigger(self, pose, timestamp):
        minimap = pose.minimap
        if not pose.ok:
            return 'yellow_missing' if pose.reason == 'standalone_yellow_missing' else None
        if minimap is None or minimap.dot_local is None:
            return None
        # 只认「跳走又跳回」：真实下落/跳跃是单向的，抖动才会回到刚才的位置（A→B→A）。
        history = [h for h in self._history if timestamp - h[0] <= self.jump_window_s*2
                   and h[2] == minimap.offset]   # 小地图卷动后旧点位不可比
        self._history = history + [(timestamp, minimap.dot_local, minimap.offset)]
        if not history:
            return None
        (x1, y1), (x0, y0) = minimap.dot_local, history[-1][1]
        if timestamp - history[-1][0] > self.jump_window_s:
            return None
        if abs(x1-x0) > self.still_px or abs(y1-y0) < self.jump_px:
            return None
        if any(abs(x-x1) <= self.still_px and abs(y-y1) <= self.still_px for _, (x, y), _ in history[:-1]):
            return 'dot_jump'
        return None

    def _box(self, pose, image):
        minimap = pose.minimap
        box = minimap.inner_box if minimap is not None and minimap.inner_box else FALLBACK_BOX
        x, y, w, h = (int(v) for v in box)
        m = self.margin_px
        x0, y0 = max(0, x-m), max(0, y-m)
        x1, y1 = min(image.shape[1], x+w+m), min(image.shape[0], y+h+m)
        return x0, y0, x1-x0, y1-y0

    @staticmethod
    def _crop(image, box):
        x, y, w, h = box
        return image[y:y+h, x:x+w].copy()

    def _persist(self, name, crops, meta):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            for kind, crop in crops.items():
                path = self.directory/f'{name}-{kind}.png'
                save_png(path, crop)
                meta[f'{kind}_path'] = path.name
            (self.directory/f'{name}.json').write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
            self._prune()
        except Exception:
            log.exception('保存小地图证据失败')

    def status(self):
        return {'saved': self.saved, 'suppressed': self.suppressed, 'directory': str(self.directory)}

    def flush(self, timeout=5.):
        pending = self._pending
        return pending is None or not wait([pending], timeout).not_done

    def close(self, timeout=5.):
        done = self.flush(timeout)
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False)
        return done

    def _prune(self):
        files = sorted(p for p in self.directory.iterdir() if p.is_file() and p.suffix in ('.png', '.json'))
        total = sum(p.stat().st_size for p in files)
        for path in files:   # 文件名以时间开头，按名排序即最旧在前
            if total <= self.limit_bytes:
                break
            size = path.stat().st_size
            path.unlink()
            total -= size


def from_config(runtime, cfg):
    """按 diagnostics.minimap_evidence 构造；关闭时返回 None。"""
    section = (cfg.get('diagnostics') or {}).get('minimap_evidence') or {}
    if not section.get('enabled', True):
        return None
    # 平铺在一个目录里（文件名以时间开头），总字节上限跨运行生效
    return MinimapEvidence(Path(runtime)/'shots'/'minimap',
                           min_interval_s=section.get('min_interval_s', 1.),
                           max_per_run=section.get('max_per_run', 400),
                           limit_bytes=int(float(section.get('limit_mb', 50))*2**20))
