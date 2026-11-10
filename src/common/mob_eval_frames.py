"""会话中低频留存无损整帧，作为怪物识别评测集的原始素材（tools/mob_eval）。

留证录像是 JPEG 压缩的，像素级模板匹配在压缩帧上的表现不代表实机，所以评测必须用无损 PNG。
两种触发：
- ``periodic``：每 ``interval_s`` 存一帧，不管有没有怪（空图背景是误报的主要来源）；
- ``count_change``：本帧某种怪的数量和上一帧不同（漏检/误报常表现为数量闪变），
  按 ``change_interval_s`` 限频。
``observe()`` 只复制画面并入队，PNG 编码和写盘在单个后台线程完成；单次运行限量、
目录总字节超限删最旧，与 HpBarEvidence 同一套约束。
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import threading

from src.common.images import save_png

log = logging.getLogger(__name__)

IDLE_MODES = ('idle', 'paused')


class MobEvalFrames:
    def __init__(self, directory, *, interval_s=30., change_interval_s=10., max_per_run=300,
                 limit_bytes=1024*2**20):
        self.directory = Path(directory)
        self.interval_s = float(interval_s)
        self.change_interval_s = float(change_interval_s)
        self.max_per_run = int(max_per_run)
        self.limit_bytes = int(limit_bytes)
        self._lock = threading.Lock()
        self._pool = None
        self._pending = None
        self._last_saved = None       # 任意触发最近一次存盘时间
        self._last_change = None
        self._previous = None         # 上一帧各种怪数量
        self.saved = self.suppressed = 0

    def _reason(self, counts, timestamp):
        previous, self._previous = self._previous, counts
        if self._last_saved is None or timestamp - self._last_saved >= self.interval_s:
            return 'periodic'
        if (previous is not None and counts != previous
                and (self._last_change is None or timestamp - self._last_change >= self.change_interval_s)):
            return 'count_change'
        return None

    def observe(self, image, detections, timestamp, *, mode, extra=None):
        """detections：本帧 MobDetector 原始输出（未经跟踪器）。返回是否入队存盘。"""
        if mode in IDLE_MODES:
            self._previous = None
            return False
        counts = Counter(d.mob_id for d in detections if not str(d.action).startswith('die'))
        with self._lock:
            reason = self._reason(counts, timestamp)
            if reason is None:
                return False
            if self.saved >= self.max_per_run:
                self.suppressed += 1
                return False
            self._last_saved = timestamp
            if reason == 'count_change':
                self._last_change = timestamp
            self.saved += 1
            frame = image[..., :3].copy()
            meta = {'saved_at': datetime.now().isoformat(timespec='milliseconds'), 'timestamp': timestamp,
                    'mode': mode, 'reason': reason,
                    'detections': [{'mob_id': d.mob_id, 'bbox': [round(float(v), 1) for v in d.bbox],
                                    'score': round(float(d.score), 4), 'action': d.action} for d in detections],
                    **(extra or {})}
            name = f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{self.saved:04d}-{reason}"
            try:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='MobEvalFrames')
                self._pending = self._pool.submit(self._persist, name, frame, meta)
            except RuntimeError:
                return False
        return True

    def _persist(self, name, frame, meta):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            save_png(self.directory/f'{name}.png', frame)
            (self.directory/f'{name}.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
            self._prune()
        except Exception:
            log.exception('保存怪物评测帧失败')

    def _prune(self):
        files = sorted(p for p in self.directory.iterdir() if p.is_file() and p.suffix in ('.png', '.json'))
        total = sum(p.stat().st_size for p in files)
        for path in files:
            if total <= self.limit_bytes:
                break
            size = path.stat().st_size
            path.unlink()
            total -= size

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


def from_config(runtime, cfg):
    section = (cfg.get('diagnostics') or {}).get('mob_eval_frames') or {}
    if not section.get('enabled', False):
        return None
    return MobEvalFrames(Path(runtime)/'shots'/'mob_eval',
                         interval_s=section.get('interval_s', 30),
                         change_interval_s=section.get('change_interval_s', 10),
                         max_per_run=section.get('max_per_run', 300),
                         limit_bytes=int(float(section.get('limit_mb', 1024))*2**20))
