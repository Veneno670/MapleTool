import argparse
import json
import logging
import math
import time
from pathlib import Path

import cv2
import psutil

from src.capture.bitblt_backend import BitBltCaptureBackend
from src.capture.dxgi_backend import DXGICaptureBackend
from src.capture.screen_capture import ScreenCapture
from src.common.config import PROJECT_ROOT, load_config
from src.common.enums import CaptureStatus
from src.common.geometry import client_rect, intersection
from src.common.logging_setup import configure_logging
from src.common.win32 import Win32API
from src.window.window_manager import WindowManager
from tools.phase1_metrics import CaptureMetrics

logger = logging.getLogger(__name__)


def _preview_position(window):
    area = client_rect(window)
    width, height = window.client_width // 2 + 20, window.client_height // 2 + 70
    for left, top, right, bottom in Win32API().monitor_rects():
        for x, y in ((left, top), (right - width, top),
                     (left, bottom - height), (right - width, bottom - height)):
            bounds = (x, y, x + width, y + height)
            if (x >= left and y >= top and not intersection(bounds, area)):
                return x, y
    raise RuntimeError("No unobscured preview space; use --headless --sample reports/client.png")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Client capture / benchmark; never sends keys")
    parser.add_argument("--config", default=str(PROJECT_ROOT / "config.json"))
    parser.add_argument("--backend", choices=["auto", "dxgi", "bitblt"], default="auto")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--sample", type=Path)
    args = parser.parse_args(argv)
    if args.seconds is not None and (not math.isfinite(args.seconds) or args.seconds <= 0):
        parser.error("--seconds must be finite and positive")
    if args.headless and args.seconds is None:
        parser.error("--headless requires --seconds")
    configure_logging()
    capture = None
    metrics = None
    result = {"status": "NEEDS_USER_TEST", "requested_backend": args.backend}
    error = None
    preview = "Phase 1 Capture (Q / Esc to close)"
    exit_code = 0
    try:
        config = load_config(args.config)
        manager = WindowManager(config.window_title)
        window = manager.find_target_window()
        if window is None:
            raise RuntimeError(manager.last_error)
        if not manager.is_capture_safe(window.hwnd):
            raise RuntimeError("WINDOW_NOT_VISIBLE: client must be fully unobscured and onscreen")
        options = {}
        if args.backend != "auto":
            backend_class = DXGICaptureBackend if args.backend == "dxgi" else BitBltCaptureBackend
            options = {"preferred_factory": backend_class, "fallback_factory": backend_class}
        capture = ScreenCapture(manager, max_consecutive_failures=config.max_consecutive_failures,
                                **options)
        capture.start(window)
        if capture.backend_name is None:
            raise RuntimeError(capture.last_error)
        result["backend"] = capture.backend_name
        result["client_size"] = [window.client_width, window.client_height]
        if not args.headless:
            x, y = _preview_position(window)
            cv2.namedWindow(preview, cv2.WINDOW_AUTOSIZE)
            cv2.moveWindow(preview, x, y)
        process = psutil.Process()
        started = time.perf_counter()
        metrics = CaptureMetrics(started)
        next_memory, next_progress = started, started + 30
        deadline = started
        sample_written = False
        while args.seconds is None or time.perf_counter() - started < args.seconds:
            frame = capture.capture()
            if capture.last_error:
                raise RuntimeError(capture.last_error)
            if frame:
                metrics.observe(frame.frame_id, frame.timestamp)
                if args.sample and not sample_written:
                    args.sample.parent.mkdir(parents=True, exist_ok=True)
                    if not cv2.imwrite(str(args.sample), frame.image_bgr):
                        raise RuntimeError("sample write failed")
                    sample_written = True
                if not args.headless:
                    debug_image = frame.image_bgr.copy()
                    text = (f"{frame.backend_name} FPS {capture.fps:.1f} "
                            f"Frame {frame.frame_id} {frame.width}x{frame.height}")
                    cv2.putText(debug_image, text, (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                                0.65, (0, 255, 0), 2)
                    cv2.imshow(preview, cv2.resize(debug_image, None, fx=0.5, fy=0.5))
                    if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                        break
                    if cv2.getWindowProperty(preview, cv2.WND_PROP_VISIBLE) < 1:
                        break
            if capture.status is CaptureStatus.BLOCKED and metrics.count:
                raise RuntimeError(capture.last_error or "CAPTURE_BLOCKED")
            now = time.perf_counter()
            if now >= next_memory:
                metrics.record_memory(now, process.memory_info().rss)
                next_memory = now + 1
            if now >= next_progress:
                logger.info("event=CAPTURE_PROGRESS seconds=%.1f frames=%s fps=%.2f",
                            now - started, metrics.count, metrics.count / (now - started))
                next_progress = now + 30
            deadline += 1 / config.target_fps
            if deadline < now:
                deadline = now
            time.sleep(max(0, deadline - now))
    except KeyboardInterrupt:
        error = "USER_INTERRUPTED"
    except Exception as exc:
        error = str(exc)
        exit_code = 2
        logger.exception("event=CAPTURE_VIEWER_BLOCKED")
    finally:
        if metrics:
            result.update(metrics.finish(time.perf_counter()))
            result["capture_status"] = "PASS" if not error and metrics.count else "FAIL"
            duration = result["elapsed_seconds"]
            result["performance_status"] = (
                "PASS" if not error and duration >= 60 and result["average_fps"] >= 55
                and result["p95_interval_ms"] is not None and result["p95_interval_ms"] <= 25
                else "FAIL" if not error and duration >= 60 else "NEEDS_USER_TEST")
            result["stability_duration_status"] = (
                "PASS" if not error and duration >= 600 and result["frame_ids_monotonic"]
                and result["timestamps_monotonic"] else "NEEDS_USER_TEST")
            result["status"] = result["capture_status"]
        result["error"] = error
        if capture:
            capture.stop()
        if not args.headless:
            cv2.destroyAllWindows()
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        summary = {k: v for k, v in result.items() if k != "memory_samples"}
        logger.info("event=CAPTURE_REPORT %s", json.dumps(summary, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
