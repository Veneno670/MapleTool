from __future__ import annotations

import queue
import threading
import time
import cv2
import numpy as np


class OpticalFlowWorker:

    def __init__(self) -> None:
        self.running = True
        self.task_queue: queue.Queue = queue.Queue(maxsize=1)
        self.result_lock = threading.Lock()
        self.latest_result: tuple[np.ndarray | None, float, float] | None = None
        self.worker_thread = threading.Thread(target=self._run, daemon=True)
        self.worker_thread.start()

    def submit(
        self,
        prev_gray_roi: np.ndarray,
        curr_gray_roi: np.ndarray,
        offset_xy: tuple[int, int],
        pred_pos_dialog: np.ndarray,
        target_radius: float,
    ) -> None:
        try:
            while not self.task_queue.empty():
                self.task_queue.get_nowait()
            self.task_queue.put_nowait((prev_gray_roi, curr_gray_roi, offset_xy, pred_pos_dialog, target_radius))
        except queue.Full:
            pass

    def get_latest(self) -> tuple[np.ndarray | None, float, float] | None:
        with self.result_lock:
            return self.latest_result

    def _run(self) -> None:
        while self.running:
            try:
                task = self.task_queue.get(timeout=0.08)
            except queue.Empty:
                continue

            prev_roi, curr_roi, offset_xy, pred_pos, target_radius = task
            rx0, ry0 = offset_xy
            h_roi, w_roi = curr_roi.shape[:2]

            scale = 1.0
            if max(h_roi, w_roi) > 360:
                scale = 360.0 / float(max(h_roi, w_roi))
                p_small = cv2.resize(prev_roi, (int(w_roi * scale), int(h_roi * scale)))
                c_small = cv2.resize(curr_roi, (int(w_roi * scale), int(h_roi * scale)))
            else:
                p_small = prev_roi
                c_small = curr_roi

            flow = cv2.calcOpticalFlowFarneback(p_small, c_small, None, 0.5, 3, 15, 3, 5, 1.2, 0)
            if scale != 1.0:
                flow = flow / scale

            bg_u = float(np.median(flow[..., 0]))
            bg_v = float(np.median(flow[..., 1]))
            diff_flow = np.sqrt((flow[..., 0] - bg_u) ** 2 + (flow[..., 1] - bg_v) ** 2)
            if scale != 1.0:
                diff_flow = cv2.resize(diff_flow, (w_roi, h_roi))
            diff_flow_smooth = cv2.GaussianBlur(diff_flow, (15, 15), 0)

            px_roi = float(pred_pos[0] - rx0)
            py_roi = float(pred_pos[1] - ry0)

            sigma = max(36.0, float(target_radius * 0.75))
            yy, xx = np.mgrid[0:h_roi, 0:w_roi]
            dist_sq = (xx - px_roi) ** 2 + (yy - py_roi) ** 2
            spatial_prior = np.exp(-dist_sq / (2.0 * (sigma ** 2)))

            weighted_flow = diff_flow_smooth * spatial_prior
            max_val = float(weighted_flow.max()) if weighted_flow.size > 0 else 0.0

            res_pos = None
            conf = 0.0
            if max_val > 0.75:
                thresh_val = max_val * 0.40
                weight = np.maximum(0.0, weighted_flow - thresh_val)
                W = float(weight.sum())
                if W > 1e-4:
                    M = cv2.moments(weight)
                    if M['m00'] > 1e-4:
                        mx = float(M['m10'] / M['m00'] + rx0)
                        my = float(M['m01'] / M['m00'] + ry0)
                        dist_to_pred = float(np.hypot(mx - pred_pos[0], my - pred_pos[1]))
                        if dist_to_pred < 45.0:
                            res_pos = np.array([mx, my], dtype=np.float32)
                            conf = float(min(1.0, max_val / 2.0))

            with self.result_lock:
                self.latest_result = (res_pos, conf, time.time())

    def stop(self) -> None:
        self.running = False
        self.worker_thread.join(timeout=0.3)
