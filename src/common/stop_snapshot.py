"""Persist the last complete game frame without waiting on capture locks.

``save()`` only records metadata and queues the frame; PNG encoding, writing and
pruning run on one background worker so the caller (often holding the combat
lock) is never blocked by disk IO. ``flush()``/``close()`` wait for pending writes.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import threading
import time
import uuid

from src.common.images import save_png

log = logging.getLogger(__name__)


class StopSnapshot:
    def __init__(self, directory, capture, limit_bytes=300*1024*1024):
        self.directory = Path(directory)
        self.capture = capture
        self.limit_bytes = limit_bytes
        self._lock = threading.Lock()
        self._last = None
        self._pool = None
        self._pending = None

    def save(self, reason, *, followup=False, packet=None):
        now = time.perf_counter()
        with self._lock:
            # A session stop is followed by the emergency-stop/close notification.
            if followup and self._last is not None and now-self._last < 2:
                return None
            self._last = now
            source = 'observed_game_frame' if packet is not None else 'latest_game_frame'
            packet = packet if packet is not None else getattr(self.capture, 'latest', None)
            stamp = datetime.now().isoformat(timespec='milliseconds')
            name = datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+uuid.uuid4().hex[:8]
            data = dict(reason=str(reason), stopped_at=stamp, stop_timestamp=now,
                        source=source, image_path=None)
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                image = None
                if packet is None:
                    data['error'] = '停止前尚未取得游戏画面'
                    if followup:
                        return data
                else:
                    age = round(max(0., now-packet.timestamp), 3)
                    data.update(frame_timestamp=packet.timestamp,
                                frame_age_s=age, frame_stale=age > 2.0,
                                frame_id=packet.frame_id, backend=packet.backend)
                    # 帧像素在捕获端每帧新建、不再修改，后台编码时直接引用即可。
                    image = packet.image
                    data['image_path'] = str(self.directory/(name+'.png'))
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='StopSnapshot')
                self._pending = self._pool.submit(self._persist, name, image, dict(data))
            except Exception as exc:
                data['error'] = str(exc)
                log.exception('保存停止截图失败')
            return data

    def _persist(self, name, image, data):
        try:
            if image is not None:
                save_png(Path(data['image_path']), image)
        except Exception as exc:
            data['error'] = str(exc)
            log.exception('保存停止截图失败')
        try:
            (self.directory/(name+'.json')).write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            self._prune()
            log.info('停止截图：%s', json.dumps(data, ensure_ascii=False))
        except Exception:
            log.exception('保存停止截图失败')

    def flush(self, timeout=5.):
        """等待已排队的截图写完；返回是否全部完成。"""
        pending = self._pending
        if pending is None:
            return True
        return not wait([pending], timeout).not_done

    def close(self, timeout=5.):
        done = self.flush(timeout)
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False)
        return done

    def _prune(self):
        # Only this feature's PNG/JSON pairs, oldest first; never touch other recordings.
        files = [p for p in self.directory.iterdir() if p.is_file() and p.suffix in ('.png', '.json')]
        total = sum(p.stat().st_size for p in files)
        groups = {}
        for path in files:
            groups.setdefault(path.stem, []).append(path)
        for _, paths in sorted(groups.items()):
            if total <= self.limit_bytes:
                break
            for path in paths:
                size = path.stat().st_size
                path.unlink()
                total -= size
