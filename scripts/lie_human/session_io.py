"""真人采集会话管理、队列调度（防背板）与 JSONL 轨迹写入。

纯 Python 模块（不依赖 cv2 / PySide6），便于独立单元测试与离线脚本复用。
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.lie_human.transforms import TRANSFORMS, point_in_roi, transform_point

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / ".runtime" / "recordings" / "lie-detector"
CLEAN_DIR = ROOT / ".runtime" / "recordings" / "lie-clean"
HUMAN_DIR = ROOT / ".runtime" / "recordings" / "lie-human"
MOUSE_DIR = ROOT / ".runtime" / "recordings" / "lie-mouse"
CURSOR_DIR = ROOT / "data" / "templates" / "cursor"

DEFAULT_ARENA_ROI = (304, 117, 758, 496)


@dataclass(frozen=True)
class CleanClip:
    """一局已去除绿准星的干净视频素材及其元数据。"""

    video_path: Path
    meta_path: Path
    source_name: str
    stem: str
    width: int
    height: int
    fps: float
    frames: int
    arena_roi: tuple[int, int, int, int]
    active_start: int
    active_end: int
    has_targets: bool
    targets: list[list[float] | None]
    modes: list[str | None]
    matched_mouse_trace: str | None
    temporal_fill_pct: float = 100.0

    @property
    def play_start(self) -> int:
        """从石盘弹出前约 0.8s 起播，保留自然倒计时入场感同时跳过前面打怪片段。"""
        lead = int(round(self.fps * 0.8))
        return max(0, min(self.frames - 1, self.active_start - lead))

    @property
    def play_end(self) -> int:
        """在石盘结束后保留约 0.5s 尾帧。"""
        tail = int(round(self.fps * 0.5))
        return max(self.play_start, min(self.frames - 1, self.active_end + tail))

    @property
    def play_duration_s(self) -> float:
        return max(0.0, (self.play_end - self.play_start + 1) / max(1.0, self.fps))


def load_clean_clip(meta_path: Path) -> CleanClip | None:
    """从 lie-clean/<stem>.json 加载 CleanClip（要求同目录存在对应 .avi）。"""
    video_path = meta_path.with_suffix(".avi")
    if not video_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    frames = int(meta.get("frames") or 0)
    if frames <= 0:
        return None
    fps = float(meta.get("fps") or 30.0)
    width = int(meta.get("width") or 1366)
    height = int(meta.get("height") or 768)
    roi_raw = meta.get("arena_roi") or list(DEFAULT_ARENA_ROI)
    if len(roi_raw) != 4:
        roi_raw = list(DEFAULT_ARENA_ROI)
    arena_roi = (int(roi_raw[0]), int(roi_raw[1]), int(roi_raw[2]), int(roi_raw[3]))

    active_start = int(meta.get("active_start") or 0)
    active_end = int(meta.get("active_end") or (frames - 1))
    active_start = max(0, min(frames - 1, active_start))
    active_end = max(active_start, min(frames - 1, active_end))

    targets = meta.get("targets")
    if not isinstance(targets, list) or len(targets) != frames:
        targets = [None] * frames
    modes = meta.get("modes")
    if not isinstance(modes, list) or len(modes) != frames:
        modes = [None] * frames

    return CleanClip(
        video_path=video_path,
        meta_path=meta_path,
        source_name=str(meta.get("source_video") or video_path.name),
        stem=video_path.stem,
        width=width,
        height=height,
        fps=fps,
        frames=frames,
        arena_roi=arena_roi,
        active_start=active_start,
        active_end=active_end,
        has_targets=bool(meta.get("has_targets") and any(t is not None for t in targets)),
        targets=targets,
        modes=modes,
        matched_mouse_trace=meta.get("matched_mouse_trace"),
        temporal_fill_pct=float(meta.get("temporal_fill_pct") or 100.0),
    )


def discover_clean_clips(clean_dir: Path = CLEAN_DIR) -> list[CleanClip]:
    """扫描所有可用的去准星干净素材。"""
    if not clean_dir.is_dir():
        return []
    clips: list[CleanClip] = []
    for meta_path in sorted(clean_dir.glob("*.json")):
        clip = load_clean_clip(meta_path)
        if clip is not None:
            clips.append(clip)
    return clips


def count_raw_videos(raw_dir: Path = RAW_DIR) -> int:
    if not raw_dir.is_dir():
        return 0
    return sum(1 for _ in raw_dir.glob("*.avi"))


def discover_human_sessions(human_dir: Path = HUMAN_DIR) -> list[dict[str, Any]]:
    """读取所有已采集真人轨迹的 header 元信息。"""
    if not human_dir.is_dir():
        return []
    sessions: list[dict[str, Any]] = []
    for jf in sorted(human_dir.glob("*.jsonl")):
        try:
            with jf.open("r", encoding="utf-8") as fh:
                first_line = fh.readline().strip()
            if not first_line:
                continue
            hdr = json.loads(first_line)
            if not isinstance(hdr, dict) or hdr.get("kind") != "header":
                continue
            hdr = dict(hdr)
            hdr["_path"] = str(jf)
            hdr["_has_video"] = jf.with_suffix(".avi").exists()
            sessions.append(hdr)
        except (OSError, json.JSONDecodeError):
            continue
    return sessions


def count_played_combos(sessions: list[dict[str, Any]]) -> dict[tuple[str, str], int]:
    """统计每个 (source_video, transform) 组合已经被手玩采集过的次数。"""
    counts: dict[tuple[str, str], int] = {}
    for hdr in sessions:
        src = str(hdr.get("source_video") or "")
        tr = str(hdr.get("transform") or "none")
        if src:
            key = (src, tr)
            counts[key] = counts.get(key, 0) + 1
    return counts


def build_round_queue(
    clips: list[CleanClip],
    played_counts: dict[tuple[str, str], int],
    *,
    augment: bool = True,
    seed: int | None = None,
) -> list[tuple[CleanClip, str]]:
    """生成防背板播放队列：优先安排玩过次数最少的 (素材, 变换) 组合，并尽量避免连续两局用同一原始素材。"""
    if not clips:
        return []
    rng = random.Random(seed)
    modes = TRANSFORMS if augment else ("none",)

    buckets: dict[int, list[tuple[CleanClip, str]]] = {}
    for clip in clips:
        for mode in modes:
            cnt = played_counts.get((clip.source_name, mode), 0)
            buckets.setdefault(cnt, []).append((clip, mode))

    ordered: list[tuple[CleanClip, str]] = []
    for cnt in sorted(buckets):
        pool = list(buckets[cnt])
        rng.shuffle(pool)
        # 贪心去相邻重复 source_name，避免刚玩完一局立刻又玩它的镜像
        while pool:
            last_stem = ordered[-1][0].stem if ordered else None
            pick_idx = 0
            for idx, (c, _m) in enumerate(pool):
                if c.stem != last_stem:
                    pick_idx = idx
                    break
            ordered.append(pool.pop(pick_idx))
    return ordered


def make_session_stem(clip_stem: str, transform: str, now: datetime | None = None) -> str:
    dt = now or datetime.now()
    return f"{dt.strftime('%Y%m%d-%H%M%S')}_{clip_stem}_{transform}"


class HumanTraceRecorder:
    """单局真人手玩轨迹内存缓存器（游玩过程零磁盘写入，结束时一次性原子落盘）。"""

    def __init__(
        self,
        clip: CleanClip,
        transform: str,
        *,
        recorded_video_name: str | None = None,
        crosshair_overlay_in_video: bool = True,
        canvas_scale: float = 1.0,
        device_pixel_ratio: float = 1.0,
        now: datetime | None = None,
    ) -> None:
        if transform not in TRANSFORMS:
            raise ValueError(f"未知变换模式：{transform}")
        self.clip = clip
        self.transform = transform
        self.recorded_video_name = recorded_video_name
        self.crosshair_overlay_in_video = bool(crosshair_overlay_in_video)
        self.canvas_scale = round(float(canvas_scale), 4)
        self.device_pixel_ratio = round(float(device_pixel_ratio), 3)
        self.created_at = (now or datetime.now().astimezone()).isoformat(timespec="seconds")

        self._t0: float | None = None
        self._last_move_t: float | None = None
        self._last_xy: tuple[float, float] | None = None
        self._events: list[dict[str, Any]] = []
        self._move_rows: list[dict[str, Any]] = []
        self._frame_rows: list[dict[str, Any]] = []

    def start(self, t0: float) -> None:
        self._t0 = float(t0)
        self._last_move_t = None
        self._last_xy = None
        self._events.clear()
        self._move_rows.clear()
        self._frame_rows.clear()

    def record_move(self, t: float, frame_idx: int, video_t: float, x: float, y: float) -> dict[str, Any]:
        """记录一条高频原始鼠标移动事件。"""
        if self._t0 is None:
            self._t0 = float(t)
        rel_t = max(0.0, float(t) - self._t0)
        dt_ms = 0.0 if self._last_move_t is None else max(0.0, (float(t) - self._last_move_t) * 1000.0)
        dx = 0.0 if self._last_xy is None else float(x) - self._last_xy[0]
        dy = 0.0 if self._last_xy is None else float(y) - self._last_xy[1]
        self._last_move_t = float(t)
        self._last_xy = (float(x), float(y))

        ox, oy = transform_point(x, y, self.clip.arena_roi, self.transform)
        row = {
            "kind": "move",
            "t": round(rel_t, 5),
            "dt_ms": round(dt_ms, 3),
            "frame": int(frame_idx),
            "video_t": round(float(video_t), 4),
            "x": round(float(x), 2),
            "y": round(float(y), 2),
            "dx": round(dx, 2),
            "dy": round(dy, 2),
            "orig_x": round(ox, 2),
            "orig_y": round(oy, 2),
            "in_arena": point_in_roi(x, y, self.clip.arena_roi),
        }
        self._events.append(row)
        self._move_rows.append(row)
        return row

    def record_frame(
        self,
        t: float,
        frame_idx: int,
        video_t: float,
        x: float | None,
        y: float | None,
    ) -> dict[str, Any]:
        """记录视频每一帧渲染时刻的鼠标位置与参考目标位置（用于精准帧对齐分析）。"""
        if self._t0 is None:
            self._t0 = float(t)
        rel_t = max(0.0, float(t) - self._t0)
        fi = int(frame_idx)

        target_orig = None
        display_target = None
        if 0 <= fi < len(self.clip.targets) and self.clip.targets[fi] is not None:
            tx, ty = float(self.clip.targets[fi][0]), float(self.clip.targets[fi][1])
            target_orig = [round(tx, 2), round(ty, 2)]
            dtx, dty = transform_point(tx, ty, self.clip.arena_roi, self.transform)
            display_target = [round(dtx, 2), round(dty, 2)]

        mode = None
        if 0 <= fi < len(self.clip.modes):
            mode = self.clip.modes[fi]

        if x is not None and y is not None:
            ox, oy = transform_point(x, y, self.clip.arena_roi, self.transform)
            cx_val, cy_val = round(float(x), 2), round(float(y), 2)
            ox_val, oy_val = round(ox, 2), round(oy, 2)
            in_arena = point_in_roi(x, y, self.clip.arena_roi)
        else:
            cx_val = cy_val = ox_val = oy_val = None
            in_arena = False

        row = {
            "kind": "frame",
            "t": round(rel_t, 5),
            "frame": fi,
            "video_t": round(float(video_t), 4),
            "x": cx_val,
            "y": cy_val,
            "orig_x": ox_val,
            "orig_y": oy_val,
            "in_arena": in_arena,
            "target": target_orig,
            "display_target": display_target,
            "mode": mode,
        }
        self._events.append(row)
        self._frame_rows.append(row)
        return row

    def build_header(self) -> dict[str, Any]:
        return {
            "kind": "header",
            "schema_version": 1,
            "created_at": self.created_at,
            "source_video": self.clip.source_name,
            "clean_video": self.clip.video_path.name,
            "recorded_video": self.recorded_video_name,
            "matched_bot_trace": self.clip.matched_mouse_trace,
            "transform": self.transform,
            "width": self.clip.width,
            "height": self.clip.height,
            "fps": round(self.clip.fps, 3),
            "arena_roi": list(self.clip.arena_roi),
            "active_start": self.clip.active_start,
            "active_end": self.clip.active_end,
            "play_start": self.clip.play_start,
            "play_end": self.clip.play_end,
            "has_targets": self.clip.has_targets,
            "crosshair_overlay_in_video": self.crosshair_overlay_in_video,
            "canvas_scale": self.canvas_scale,
            "device_pixel_ratio": self.device_pixel_ratio,
            "move_count": len(self._move_rows),
            "frame_count": len(self._frame_rows),
        }

    def get_split_rows(self) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        return self.build_header(), list(self._move_rows), list(self._frame_rows)

    def save(self, out_path: Path) -> Path:
        """原子写入 JSONL 文件（先写 .tmp 再替换）。"""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
        header = self.build_header()
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(header, ensure_ascii=False) + "\n")
            for ev in self._events:
                fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        tmp_path.replace(out_path)
        return out_path
