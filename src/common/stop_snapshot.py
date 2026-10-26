"""Persist the last complete game frame without waiting on capture locks."""
from datetime import datetime
import json
import logging
from pathlib import Path
import threading
import time
import uuid

from src.bridge.recorder import save_png

log = logging.getLogger(__name__)


class StopSnapshot:
    def __init__(self, directory, capture, limit_bytes=300*1024*1024):
        self.directory = Path(directory)
        self.capture = capture
        self.limit_bytes = limit_bytes
        self._lock = threading.Lock()
        self._last = None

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
                if packet is None:
                    data['error'] = '停止前尚未取得游戏画面'
                else:
                    data.update(frame_timestamp=packet.timestamp,
                                frame_age_s=round(max(0., now-packet.timestamp), 3),
                                frame_id=packet.frame_id, backend=packet.backend)
                    path = self.directory/(name+'.png')
                    save_png(path, packet.image)
                    data['image_path'] = str(path)
                (self.directory/(name+'.json')).write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                self._prune()
                log.info('停止截图：%s', json.dumps(data, ensure_ascii=False))
            except Exception as exc:
                data['error'] = str(exc)
                log.exception('保存停止截图失败')
            return data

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
