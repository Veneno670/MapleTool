import numpy as np


class CaptureMetrics:
    """Numeric measurements only; never retain image history."""
    def __init__(self, started_at: float):
        self.started_at = started_at
        self.count = 0
        self.last_id = None
        self.last_timestamp = None
        self.frame_ids_monotonic = True
        self.timestamps_monotonic = True
        self.intervals = []
        self.memory = []

    def observe(self, frame_id: int, timestamp: float):
        if self.last_id is not None:
            self.frame_ids_monotonic &= frame_id > self.last_id
            self.timestamps_monotonic &= timestamp > self.last_timestamp
            self.intervals.append((timestamp - self.last_timestamp) * 1000)
        self.last_id, self.last_timestamp = frame_id, timestamp
        self.count += 1

    def record_memory(self, timestamp: float, rss_bytes: int):
        self.memory.append({"elapsed_seconds": timestamp - self.started_at,
                            "rss_bytes": rss_bytes})

    def finish(self, finished_at: float):
        elapsed = finished_at - self.started_at
        # Exclude the first minute of cache warm-up from the long-run trend.
        stable = [sample for sample in self.memory if sample["elapsed_seconds"] >= 60]
        slope = None
        if len(stable) >= 10:
            xs = np.array([s["elapsed_seconds"] for s in stable])
            ys = np.array([s["rss_bytes"] for s in stable], dtype=float)
            slope = float(np.polyfit(xs, ys, 1)[0])
        return {"valid_frames": self.count, "elapsed_seconds": elapsed,
                "average_fps": self.count / elapsed if elapsed > 0 else 0.0,
                "p95_interval_ms": float(np.percentile(self.intervals, 95))
                    if self.intervals else None,
                "frame_ids_monotonic": bool(self.frame_ids_monotonic),
                "timestamps_monotonic": bool(self.timestamps_monotonic),
                "memory_samples": self.memory, "stable_rss_slope_bytes_per_second": slope}
