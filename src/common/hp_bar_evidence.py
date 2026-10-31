"""会话中检测到怪物血条时留存裁图，供离线分析（填充颜色/比例、与怪物框的位置、判死时机）。

``observe()`` 只裁小块图并入队，PNG 编码和写盘在单个后台线程完成；
每个血条位置限频、单次运行限量、目录总字节超限删最旧，与 MinimapEvidence 同一套约束。
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import threading

from src.common.images import save_png

log = logging.getLogger(__name__)

IDLE_MODES = ('idle', 'paused')


class HpBarEvidence:
    def __init__(self, directory, *, min_interval_s=.25, max_per_run=2000, limit_bytes=150*2**20,
                 pad=(40, 16, 110), linked_empty_every=5):
        self.directory = Path(directory)
        self.min_interval_s = float(min_interval_s)
        # 已关联上的空血条（判死成功，10-31 长测已核实）只抽样存，免得 7 分钟就把名额用光；
        # 未关联、有填充的照常全存
        self.linked_empty_every = max(1, int(linked_empty_every))
        self._linked_empty_seen = 0
        self.max_per_run = int(max_per_run)
        self.limit_bytes = int(limit_bytes)
        self.pad_x, self.pad_up, self.pad_down = pad   # 左右各、血条上方、血条下方（含怪物本体）
        self._lock = threading.Lock()
        self._pool = None
        self._pending = None
        self._last = []          # [(timestamp, x, y)]：同一位置短时间内不重复存
        self.saved = self.suppressed = 0

    def observe(self, image, bars, timestamp, *, mode, links=None, extra=None):
        """bars：本帧检测到的全部血条；links：{bar 下标: 关联怪物摘要}。返回本次存了几份。"""
        if mode in IDLE_MODES or not bars:
            return 0
        links = links or {}
        count = 0
        with self._lock:
            self._last = [item for item in self._last if timestamp - item[0] < self.min_interval_s]
            for index, bar in enumerate(bars):
                if any(abs(bar.x-x) <= 8 and abs(bar.y-y) <= 8 for _, x, y in self._last):
                    continue
                link = links.get(index)
                if bar.empty and link and link.get('linked', True):
                    self._linked_empty_seen += 1
                    if (self._linked_empty_seen - 1) % self.linked_empty_every:
                        continue
                if self.saved >= self.max_per_run:
                    self.suppressed += 1
                    continue
                self._last.append((timestamp, bar.x, bar.y))
                self.saved += 1
                x0, y0 = max(0, bar.x-self.pad_x), max(0, bar.y-self.pad_up)
                x1 = min(image.shape[1], bar.x+bar.w+self.pad_x)
                y1 = min(image.shape[0], bar.bottom+self.pad_down)
                crop = image[y0:y1, x0:x1].copy()
                linked = bool(link and link.get('linked', True))
                meta = {'saved_at': datetime.now().isoformat(timespec='milliseconds'), 'timestamp': timestamp,
                        'mode': mode, 'crop_origin': [x0, y0],
                        'bar': {'x': bar.x, 'y': bar.y, 'w': bar.w, 'h': bar.h, 'fill': bar.fill,
                                'border': bar.border, 'dark': bar.dark, 'empty': bar.empty},
                        'mob': link if linked else None, 'nearest': None if linked else link, **(extra or {})}
                kind = 'empty' if bar.empty else f'fill{int(round(bar.fill*100)):03d}'
                name = f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{self.saved:04d}-{kind}"
                try:
                    if self._pool is None:
                        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='HpBarEvidence')
                    self._pending = self._pool.submit(self._persist, name, crop, meta)
                    count += 1
                except RuntimeError:
                    return count
        return count

    def _persist(self, name, crop, meta):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            save_png(self.directory/f'{name}.png', crop)
            (self.directory/f'{name}.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
            self._prune()
        except Exception:
            log.exception('保存血条证据失败')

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

    def close(self, timeout=5.):
        done = self.flush(timeout)
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False)
        return done


def from_config(runtime, cfg):
    section = (cfg.get('diagnostics') or {}).get('hp_bar_evidence') or {}
    if not section.get('enabled', True):
        return None
    return HpBarEvidence(Path(runtime)/'shots'/'hp_bars',
                         min_interval_s=section.get('min_interval_s', .25),
                         max_per_run=section.get('max_per_run', 2000),
                         limit_bytes=int(float(section.get('limit_mb', 150))*2**20),
                         linked_empty_every=section.get('linked_empty_every', 5))
