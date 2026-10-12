"""只保存注入的预览帧；写盘在后台线程，队列与总量都有上限。"""
from datetime import datetime
import json
import math
from pathlib import Path
import queue
import re
import threading
import time
import uuid
import cv2

MANIFEST_RESERVE = 65536
PRODUCER = "mapletool-m7"


def save_snapshot(paths, frame):
    if frame is None:
        raise ValueError("暂无模拟画面可保存")
    directory = paths.shots_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = paths.checked(directory / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".png"))
    ok, buf = cv2.imencode(".png", frame.image)
    if not ok:
        raise OSError("截图编码失败")
    with path.open("xb") as stream:
        stream.write(buf.tobytes())
    return path


class PreviewRecorder:
    def __init__(self, paths, session_limit_bytes=64*2**20, directory_limit_bytes=512*2**20):
        self.paths = paths
        self.session_limit = int(session_limit_bytes)
        self.directory_limit = int(directory_limit_bytes)
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.running = False
        self.reason = ""
        self.error = ""
        self.output = None
        self.frames = []
        self.dropped_count = 0
        self.bytes_saved = 0
        self._lease = None

    def _release_lease(self):
        if self._lease is not None:
            self.paths.checked(self._lease).rmdir()
            self._lease = None

    def _prune_completed(self):
        """只在空间不足时删除清单可核对且没有未知文件的已完成录制。"""
        directory = self.paths.recordings_dir
        for folder in sorted(directory.iterdir(), key=lambda p: p.name):
            if self._usage() + MANIFEST_RESERVE <= self.directory_limit:
                break
            if folder == self._lease or folder.is_symlink() or not folder.is_dir():
                continue
            self.paths.checked(folder)
            manifest_path = self.paths.checked(folder / "manifest.json")
            try:
                if manifest_path.stat().st_size > MANIFEST_RESERVE:
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if (manifest.get("producer") != PRODUCER or manifest.get("version") != 1
                        or manifest.get("demo") is not True
                        or manifest.get("reason") not in ("duration", "user_stop", "closed", "byte_limit", "error")):
                    continue
                names = [entry["file"] for entry in manifest["frames"]]
                if any(not isinstance(name, str) or not re.fullmatch(r"\d{5}\.jpg", name) for name in names):
                    continue
                children = list(folder.iterdir())
                if {p.name for p in children} != set(names) | {"manifest.json"}:
                    continue
                # Resolve every target before unlinking; never recursively delete a folder.
                if any(p.is_symlink() or not p.is_file() for p in children):
                    continue
                checked = [self.paths.checked(p) for p in children]
                for path in checked:
                    path.unlink()
                folder.rmdir()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue

    def _usage(self):
        total = 0
        directory = self.paths.recordings_dir
        if not directory.exists():
            return 0
        for path in directory.rglob("*"):
            checked = self.paths.checked(path)
            if checked.is_file():
                total += checked.stat().st_size
        return total

    def start(self, duration_s=10, fps=5):
        if (isinstance(duration_s, bool) or not isinstance(duration_s, (float, int))
                or not math.isfinite(duration_s) or not 0 < duration_s <= 30
                or type(fps) is not int or not 1 <= fps <= 5):
            raise ValueError("录制时长须大于0且不超过30秒，采样上限1–5Hz")
        with self._lock:
            if self.running or (self._thread and self._thread.is_alive()):
                raise RuntimeError("录制尚未结束")
            self.error, self.reason = "", ""
            self.frames, self.bytes_saved, self.dropped_count = [], 0, 0
            if self.session_limit < MANIFEST_RESERVE:
                raise ValueError("单次预算不足以保存录制清单")
            self.paths.recordings_dir.mkdir(parents=True, exist_ok=True)
            lease = self.paths.checked(self.paths.recordings_dir / ".active")
            try:
                lease.mkdir()
            except FileExistsError as exc:
                raise RuntimeError("其他 M7 录制正在使用此目录；异常退出残留须人工确认后清理") from exc
            self._lease = lease
            try:
                self._prune_completed()
                self._usage_at_start = self._usage()
                if self._usage_at_start + MANIFEST_RESERVE > self.directory_limit:
                    raise OSError("M7录制目录预算不足；未知文件保留，请先整理已完成录制")
                name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
                self.output = self.paths.checked(self.paths.recordings_dir / name)
                self.output.mkdir()
                self._queue = queue.Queue(maxsize=2)
                self._stop.clear()
                self._deadline = time.monotonic() + float(duration_s)
                self._fps = fps
                self.running = True
                self._thread = threading.Thread(target=self._write, name="M7Recorder")
                self._thread.start()
            except Exception:
                self.running = False
                self._release_lease()
                raise

    def offer(self, frame):
        with self._lock:
            if not self.running or self._stop.is_set() or frame is None:
                return
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                self.dropped_count += 1

    def _encode(self, frame):
        ok, buf = cv2.imencode(".jpg", frame.image, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise OSError("JPEG编码失败")
        return buf.tobytes()

    def _write(self):
        seen, last_write = set(), -math.inf
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= self._deadline:
                    self.reason = "duration"
                    break
                try:
                    frame = self._queue.get(timeout=min(.05, self._deadline-now))
                except queue.Empty:
                    continue
                now = time.monotonic()
                if frame.frame_id in seen or now - last_write < 1/self._fps:
                    continue
                payload = self._encode(frame)
                if (self.bytes_saved + len(payload) + MANIFEST_RESERVE > self.session_limit
                        or self._usage() + len(payload)
                        + MANIFEST_RESERVE > self.directory_limit):
                    self.reason = "byte_limit"
                    break
                path = self.paths.checked(self.output / f"{len(self.frames):05d}.jpg")
                with path.open("xb") as stream:
                    stream.write(payload)
                self.frames.append({"file": path.name, "frame_id": frame.frame_id,
                                    "timestamp": frame.timestamp})
                seen.add(frame.frame_id)
                self.bytes_saved += len(payload)
                last_write = now
        except Exception as exc:
            self.error, self.reason = str(exc), "error"
        finally:
            if not self.reason:
                self.reason = "user_stop"
            manifest = {"producer": PRODUCER, "version": 1, "demo": True,
                        "fps_limit": self._fps, "frames": self.frames, "reason": self.reason,
                        "error": self.error, "dropped": self.dropped_count,
                        "bytes_saved": self.bytes_saved}
            try:
                path = self.paths.checked(self.output / "manifest.json")
                path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as exc:
                self.error = str(exc)
                self.reason = "manifest_error"
            with self._lock:
                self.running = False
                try:
                    self._release_lease()
                except OSError as exc:
                    self.error = str(exc)

    def stop(self):
        with self._lock:
            if not self.running:
                return
            self.reason = "user_stop"
            self._stop.set()

    def close(self):
        with self._lock:
            if self.running:
                self.reason = "closed"
                self._stop.set()
        if self._thread:
            self._thread.join()
