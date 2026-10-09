"""实验录制：执行动作序列的同时按时间戳保存 Client Area（或 ROI）帧与键事件，供物理标定离线分析。"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2

from src.bridge.actions import ActionError, SequenceExecutor, validate
from src.capture.capture import CaptureManager


def save_png(path: Path, image) -> None:
    ok, buf = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {path}")
    buf.tofile(str(path))  # 兼容中文路径


def parse_roi(roi, size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = size
    if roi in (None, "client"):
        return (0, 0, w, h)
    if not (isinstance(roi, list) and len(roi) == 4):
        raise ActionError("roi 必须是 'client' 或 [x, y, w, h]")
    x, y, rw, rh = (int(v) for v in roi)
    if x < 0 or y < 0 or rw <= 0 or rh <= 0 or x + rw > w or y + rh > h:
        raise ActionError(f"roi 越界: {roi}")
    return (x, y, rw, rh)


class ExperimentRecorder:
    def __init__(self, capture: CaptureManager, executor: SequenceExecutor, root: Path,
                 max_record_ms: int, max_fps: int):
        self.capture = capture
        self.executor = executor
        self.root = Path(root)
        self.max_record_ms = max_record_ms
        self.max_fps = max_fps
        self._events: list[dict] | None = None
        executor.driver.add_listener(self._on_key)

    def _on_key(self, key: str, down: bool, ts: float) -> None:
        if self._events is not None:
            self._events.append({"t": ts, "key": key, "down": down})

    def run(self, steps, pre_ms: int = 300, post_ms: int = 1000, fps: int = 30,
               roi=None, label: str = "") -> dict:
        fps = max(1, min(int(fps), self.max_fps))
        pre_ms, post_ms = int(pre_ms), int(post_ms)
        _, planned = validate(steps, self.executor.allowed_keys, self.executor.limits)
        if pre_ms < 0 or post_ms < 0 or pre_ms + planned + post_ms > self.max_record_ms:
            raise ActionError(f"录制总时长超过上限 {self.max_record_ms}ms")
        first = self.capture.get_frame()
        if first is None:
            raise ActionError(f"无法取帧: {self.capture.last_error}")
        x, y, w, h = parse_roi(roi, (first.image.shape[1], first.image.shape[0]))
        out = self.root / datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        (out / "frames").mkdir(parents=True)

        frames: list[dict] = []
        stop = threading.Event()

        def record():
            last_id, period = -1, 1.0 / fps
            while not stop.is_set():
                t_next = time.perf_counter() + period
                pkt = self.capture.get_frame()
                if pkt is not None and pkt.frame_id != last_id:
                    last_id = pkt.frame_id
                    name = f"{len(frames):05d}.png"
                    save_png(out / "frames" / name, pkt.image[y:y + h, x:x + w])
                    frames.append({"file": name, "t": pkt.timestamp, "frame_id": pkt.frame_id,
                                   "backend": pkt.backend})
                time.sleep(max(0.0, t_next - time.perf_counter()))

        self._events = []
        t_start = time.perf_counter()
        thread = threading.Thread(target=record, daemon=True, name="ExperimentRecorder")
        thread.start()
        result = None
        try:
            time.sleep(pre_ms / 1000.0)
            result = self.executor.run(steps)
            budget = max(0, self.max_record_ms - pre_ms - int(result["elapsed_ms"]))
            time.sleep(min(post_ms, budget) / 1000.0)
        finally:
            stop.set()
            thread.join(timeout=2.0)
            events, self._events = self._events, None
        info = self.capture.window_info()
        meta = {
            "label": label,
            "t_start": t_start,
            "roi": [x, y, w, h],
            "fps_requested": fps,
            "steps": steps,
            "result": result,
            "key_events": events,
            "frames": frames,
            "window": None if info is None else {"client": info.client, "dpi": info.dpi},
        }
        (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
        return {"dir": str(out), "frames": len(frames), "result": result}
