"""测谎小游戏真人轨迹采集 + 同步视频录制工具（PySide6 1:1 交互回放）。

功能要点：
1. 读取 .runtime/recordings/lie-clean/ 下的去绿准星视频，按原 30fps 精准节拍播放。
2. 支持石盘区域 4 向镜像/旋转防背板（15 局原始录像扩展为 60 局），同时自动将采集坐标逆映射回原视频坐标系。
3. 关闭 Qt 高频鼠标事件压缩，以原始鼠标回报率（125~1000Hz）采集每条鼠标移动事件，并记录逐帧对齐快照，
   游玩结束原子写入 .runtime/recordings/lie-human/<ts>_<source>_<transform>.jsonl。
4. 独立后台线程异步录制本次手玩视频（MJPG .avi，可选叠画真实绿色准星），零 UI 阻塞、零采集延迟；
   若中途按 Esc 放弃或 R 重玩，自动清理未完成的残缺录像。
5. 内置“生成去准星素材”与“真人 vs 算法对比报告”弹窗。

用法：
    python -m scripts.lie_human.collector
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import QCoreApplication, QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.lie_human import analyze_human
from scripts.lie_human.session_io import (
    CLEAN_DIR,
    CURSOR_DIR,
    HUMAN_DIR,
    MOUSE_DIR,
    RAW_DIR,
    CleanClip,
    HumanTraceRecorder,
    build_round_queue,
    count_played_combos,
    count_raw_videos,
    discover_clean_clips,
    discover_human_sessions,
    make_session_stem,
)
from scripts.lie_human.transforms import TRANSFORM_LABELS, transform_frame


class CrosshairAsset:
    """加载真实冒险岛绿色瞄准准星贴图（含透明掩膜），缺失时自动生成矢量兜底。"""

    def __init__(self, cursor_dir: Path = CURSOR_DIR) -> None:
        self.bgr, self.alpha = self._load_or_build(cursor_dir)
        self.height, self.width = self.bgr.shape[:2]
        self.pixmap = self._to_pixmap(self.bgr, self.alpha)

    @staticmethod
    def _load_or_build(cursor_dir: Path) -> tuple[np.ndarray, np.ndarray]:
        img_p = cursor_dir / "crosshair.png"
        msk_p = cursor_dir / "crosshair_mask.png"
        if img_p.exists() and msk_p.exists():
            bgr = cv2.imread(str(img_p), cv2.IMREAD_COLOR)
            msk = cv2.imread(str(msk_p), cv2.IMREAD_GRAYSCALE)
            if bgr is not None and msk is not None and bgr.shape[:2] == msk.shape[:2]:
                alpha = (msk.astype(np.float32) / 255.0)[..., None]
                return bgr, alpha

        # 矢量兜底：43x43 绿黑双描边瞄准圈
        size = 43
        c = size // 2
        bgr = np.zeros((size, size, 3), dtype=np.uint8)
        msk = np.zeros((size, size), dtype=np.uint8)
        cv2.circle(msk, (c, c), 15, 255, 5, lineType=cv2.LINE_AA)
        cv2.line(msk, (c, 2), (c, c - 7), 255, 4, lineType=cv2.LINE_AA)
        cv2.line(msk, (c, c + 7), (c, size - 3), 255, 4, lineType=cv2.LINE_AA)
        cv2.line(msk, (2, c), (c - 7, c), 255, 4, lineType=cv2.LINE_AA)
        cv2.line(msk, (c + 7, c), (size - 3, c), 255, 4, lineType=cv2.LINE_AA)
        cv2.circle(msk, (c, c), 3, 255, -1, lineType=cv2.LINE_AA)

        # 黑色外描边 + 亮绿内核
        bgr[msk > 0] = (18, 28, 18)
        cv2.circle(bgr, (c, c), 15, (60, 245, 70), 2, lineType=cv2.LINE_AA)
        cv2.line(bgr, (c, 3), (c, c - 7), (60, 245, 70), 2, lineType=cv2.LINE_AA)
        cv2.line(bgr, (c, c + 7), (c, size - 4), (60, 245, 70), 2, lineType=cv2.LINE_AA)
        cv2.line(bgr, (3, c), (c - 7, c), (60, 245, 70), 2, lineType=cv2.LINE_AA)
        cv2.line(bgr, (c + 7, c), (size - 4, c), (60, 245, 70), 2, lineType=cv2.LINE_AA)
        cv2.circle(bgr, (c, c), 2, (90, 255, 90), -1, lineType=cv2.LINE_AA)
        alpha = (msk.astype(np.float32) / 255.0)[..., None]
        return bgr, alpha

    @staticmethod
    def _to_pixmap(bgr: np.ndarray, alpha: np.ndarray) -> QPixmap:
        h, w = bgr.shape[:2]
        rgba = np.empty((h, w, 4), dtype=np.uint8)
        rgba[..., 0] = bgr[..., 2]
        rgba[..., 1] = bgr[..., 1]
        rgba[..., 2] = bgr[..., 0]
        rgba[..., 3] = np.clip(alpha[..., 0] * 255.0, 0, 255).astype(np.uint8)
        rgba = np.ascontiguousarray(rgba)
        qimg = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888)
        return QPixmap.fromImage(qimg.copy())

    def blend_onto_bgr(self, frame_bgr: np.ndarray, cx: float, cy: float) -> np.ndarray:
        """在后台录屏线程中将绿色准星无损叠加到 BGR 帧副本（绝不修改主线程共享缓冲）。"""
        out = frame_bgr.copy()
        fh, fw = out.shape[:2]
        x0 = int(round(cx)) - self.width // 2
        y0 = int(round(cy)) - self.height // 2
        x1, y1 = x0 + self.width, y0 + self.height

        dx0, dy0 = max(0, x0), max(0, y0)
        dx1, dy1 = min(fw, x1), min(fh, y1)
        if dx1 <= dx0 or dy1 <= dy0:
            return out

        sx0, sy0 = dx0 - x0, dy0 - y0
        sx1, sy1 = sx0 + (dx1 - dx0), sy0 + (dy1 - dy0)

        dst = out[dy0:dy1, dx0:dx1].astype(np.float32)
        src = self.bgr[sy0:sy1, sx0:sx1].astype(np.float32)
        a = self.alpha[sy0:sy1, sx0:sx1]
        blended = np.clip(src * a + dst * (1.0 - a), 0, 255).astype(np.uint8)
        out[dy0:dy1, dx0:dx1] = blended
        return out


class AsyncVideoRecorder:
    """后台线程 MJPG 视频录制器：完全隔离磁盘编码 I/O，确保鼠标采集零卡顿。"""

    def __init__(
        self,
        out_path: Path,
        width: int,
        height: int,
        fps: float,
        crosshair: CrosshairAsset,
        *,
        overlay_crosshair: bool = True,
    ) -> None:
        self.out_path = out_path
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.crosshair = crosshair
        self.overlay_crosshair = bool(overlay_crosshair)

        self._queue: queue.Queue[tuple[np.ndarray, tuple[float, float] | None] | None] = queue.Queue(maxsize=240)
        self._cancel = threading.Event()
        self.frames_written = 0
        self.frames_dropped = 0
        self.error: str | None = None
        self._closed = False

        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, name="LieHumanVideoRecorder", daemon=True)
        self._thread.start()

    def push(self, frame_bgr: np.ndarray, cursor_xy: tuple[float, float] | None) -> None:
        if self._closed or self._cancel.is_set():
            return
        try:
            self._queue.put_nowait((frame_bgr, cursor_xy))
        except queue.Full:
            self.frames_dropped += 1

    def _run(self) -> None:
        writer = cv2.VideoWriter(
            str(self.out_path),
            cv2.VideoWriter_fourcc(*"MJPG"),
            self.fps,
            (self.width, self.height),
        )
        if not writer.isOpened():
            self.error = f"无法创建录屏文件：{self.out_path}"
            return
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                if self._cancel.is_set():
                    continue
                frame_bgr, cursor_xy = item
                if self.overlay_crosshair and cursor_xy is not None:
                    frame_bgr = self.crosshair.blend_onto_bgr(frame_bgr, cursor_xy[0], cursor_xy[1])
                writer.write(frame_bgr)
                self.frames_written += 1
        except Exception as exc:  # pragma: no cover - runtime guard
            self.error = str(exc)
        finally:
            writer.release()

    def finish(self) -> tuple[int, int, str | None]:
        """正常结束录制，等待队列刷盘完成。"""
        if not self._closed:
            self._closed = True
            self._put_sentinel()
            self._thread.join(timeout=15.0)
        return self.frames_written, self.frames_dropped, self.error

    def abort(self) -> None:
        """中止录制并删除未完成的残缺录像文件。"""
        if not self._closed:
            self._closed = True
            self._cancel.set()
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            self._put_sentinel()
            self._thread.join(timeout=5.0)
        try:
            if self.out_path.exists():
                self.out_path.unlink()
        except OSError:
            pass

    def _put_sentinel(self) -> None:
        while True:
            try:
                self._queue.put(None, timeout=0.2)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass


class CleanWorkerThread(QThread):
    """后台运行 clean_video.process_all，避免阻塞 GUI 主线程。"""

    progress_msg = Signal(str)
    finished_ok = Signal(int, str)

    def __init__(self, *, with_yolo: bool, preview: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.with_yolo = with_yolo
        self.preview = preview

    def run(self) -> None:
        try:
            from scripts.lie_human import clean_video

            outputs = clean_video.process_all(
                RAW_DIR,
                CLEAN_DIR,
                with_yolo=self.with_yolo,
                force=False,
                preview=self.preview,
                progress=self.progress_msg.emit,
            )
            self.finished_ok.emit(len(outputs), "")
        except Exception as exc:  # pragma: no cover - runtime guard
            self.finished_ok.emit(0, str(exc))


class ReportDialog(QDialog):
    """真人 vs 算法指标对比报告弹窗。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("真人轨迹 vs 当前算法 对比报告")
        self.resize(920, 620)

        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(self)
        self.text.setReadOnly(True)
        font = QFont("Consolas", 10)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.text.setFont(font)
        layout.addWidget(self.text)

        btns = QHBoxLayout()
        btn_refresh = QPushButton("刷新报告", self)
        btn_copy = QPushButton("复制全文", self)
        btn_close = QPushButton("关闭", self)
        btn_refresh.clicked.connect(self.refresh)
        btn_copy.clicked.connect(self._copy)
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_refresh)
        btns.addWidget(btn_copy)
        btns.addStretch(1)
        btns.addWidget(btn_close)
        layout.addLayout(btns)
        self.refresh()

    def refresh(self) -> None:
        self.text.setPlainText(analyze_human.format_report(HUMAN_DIR, MOUSE_DIR))

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())


class GameCanvas(QWidget):
    """1:1 测谎游戏回放与高频鼠标采集画布。"""

    round_finished = Signal(dict, str, str)  # summary_dict, jsonl_path, video_path_or_empty
    round_aborted = Signal()
    scale_changed = Signal(int, int, float)  # draw_w, draw_h, scale_ratio

    def __init__(self, crosshair: CrosshairAsset, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.crosshair = crosshair
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(683, 384)

        self.state = "empty"  # empty | ready | playing | finished
        self.clip: CleanClip | None = None
        self.transform = "none"
        self.round_index = 1
        self.total_played = 0

        self._cap: cv2.VideoCapture | None = None
        self._frame_pixmap: QPixmap | None = None
        self._current_frame_idx = 0
        self._play_t0 = 0.0
        self._cursor_xy: tuple[float, float] | None = None
        self._draw_rect = QRectF(0, 0, 1366, 768)
        self._draw_scale = 1.0

        self._trace: HumanTraceRecorder | None = None
        self._video_rec: AsyncVideoRecorder | None = None
        self._session_stem = ""
        self._record_video_enabled = True
        self._overlay_crosshair_enabled = True

        self._overlay_title = ""
        self._overlay_body = ""
        self._overlay_hint = ""

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(4)
        self._timer.timeout.connect(self._on_tick)

    def set_empty(self, raw_count: int) -> None:
        self.abort_if_playing(emit_signal=False)
        self.state = "empty"
        self.clip = None
        self._frame_pixmap = None
        if raw_count > 0:
            self._overlay_title = f"检测到 {raw_count} 局原始测谎录像，尚未生成去准星素材"
            self._overlay_body = "点击上方「生成去准星素材」按钮（约需几十秒）\n程序会自动用时域配准擦除原录像里的绿色瞄准框，并提取参考目标轨迹。"
            self._overlay_hint = "生成完成后即可按 [空格] 开始 1:1 真人手玩采集"
        else:
            self._overlay_title = "未找到测谎录像"
            self._overlay_body = f"原始目录为空：{RAW_DIR}"
            self._overlay_hint = "请先有测谎小游戏录像后再来采集"
        self.unsetCursor()
        self.update()

    def load_round(self, clip: CleanClip, transform: str, *, round_index: int, total_played: int) -> bool:
        self.abort_if_playing(emit_signal=False)
        self._release_cap()
        cap = cv2.VideoCapture(str(clip.video_path))
        if not cap.isOpened():
            self.state = "empty"
            self._overlay_title = f"无法打开素材：{clip.video_path.name}"
            self._overlay_body = "请检查视频文件是否完整，或重新生成去准星素材。"
            self._overlay_hint = ""
            self.update()
            return False

        self.clip = clip
        self.transform = transform
        self.round_index = round_index
        self.total_played = total_played
        self._cap = cap
        self._current_frame_idx = clip.play_start

        frame = self._seek_and_read(clip.play_start)
        if frame is not None:
            frame = transform_frame(frame, clip.arena_roi, transform)
            self._set_pixmap_from_bgr(frame)

        self.state = "ready"
        tr_label = TRANSFORM_LABELS.get(transform, transform)
        target_tag = "含参考目标轨迹" if clip.has_targets else "无目标轨迹（仅采集纯鼠标运动学）"
        self._overlay_title = f"准备第 {round_index} 局  |  {clip.stem}  [{tr_label}]"
        self._overlay_body = (
            f"有效时长约 {clip.play_duration_s:.1f}s  ·  {target_tag}  ·  历史已采 {total_played} 局\n"
            f"请把鼠标自然放在石盘区域附近，像平时打测谎一样全程用绿准星跟住白色发光图形。"
        )
        self._overlay_hint = "[空格] 开始本局    [N] 换一局    [R] 重置预览"
        self.unsetCursor()
        self._recompute_draw_rect()
        self.update()
        return True

    def start_round(self, *, record_video: bool, overlay_crosshair: bool) -> bool:
        if self.clip is None or self.state not in ("ready", "finished"):
            return False
        if self.state == "finished":
            if not self.load_round(
                self.clip, self.transform, round_index=self.round_index, total_played=self.total_played
            ):
                return False

        assert self.clip is not None
        self._record_video_enabled = bool(record_video)
        self._overlay_crosshair_enabled = bool(overlay_crosshair)
        self._session_stem = make_session_stem(self.clip.stem, self.transform)

        # 重新定位到 play_start，确保首帧完整录制
        first_frame = self._seek_and_read(self.clip.play_start)
        if first_frame is None:
            return False
        first_frame = transform_frame(first_frame, self.clip.arena_roi, self.transform)
        self._current_frame_idx = self.clip.play_start
        self._set_pixmap_from_bgr(first_frame)

        rec_video_name: str | None = None
        if self._record_video_enabled:
            video_out = HUMAN_DIR / f"{self._session_stem}.avi"
            rec_video_name = video_out.name
            self._video_rec = AsyncVideoRecorder(
                video_out,
                self.clip.width,
                self.clip.height,
                self.clip.fps,
                self.crosshair,
                overlay_crosshair=self._overlay_crosshair_enabled,
            )
        else:
            self._video_rec = None

        self._trace = HumanTraceRecorder(
            self.clip,
            self.transform,
            recorded_video_name=rec_video_name,
            crosshair_overlay_in_video=self._overlay_crosshair_enabled,
            canvas_scale=self._draw_scale,
            device_pixel_ratio=self.devicePixelRatioF(),
        )

        # 读取当前鼠标位置作为初始准星点
        local_pt = self.mapFromGlobal(QCursor.pos())
        self._cursor_xy = self._widget_to_client(float(local_pt.x()), float(local_pt.y()))

        now = time.perf_counter()
        self._play_t0 = now
        self._trace.start(now)
        self._trace.record_frame(
            now,
            self._current_frame_idx,
            self._current_frame_idx / self.clip.fps,
            self._cursor_xy[0],
            self._cursor_xy[1],
        )
        if self._video_rec is not None:
            self._video_rec.push(first_frame, self._cursor_xy)

        self.state = "playing"
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setFocus()
        self._timer.start()
        self.update()
        return True

    def abort_if_playing(self, *, emit_signal: bool = True) -> None:
        was_playing = self.state == "playing"
        self._timer.stop()
        if self._video_rec is not None:
            self._video_rec.abort()
            self._video_rec = None
        self._trace = None
        self.unsetCursor()
        if was_playing:
            self.state = "ready"
            self._overlay_title = "本局已放弃（未保存轨迹与视频）"
            self._overlay_body = "未完成的录屏文件已自动清理。"
            self._overlay_hint = "[空格] 重新开始本局    [N] 切换下一局"
            self.update()
            if emit_signal:
                self.round_aborted.emit()

    def shutdown(self) -> None:
        self.abort_if_playing(emit_signal=False)
        self._release_cap()

    def _release_cap(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None

    def _seek_and_read(self, frame_idx: int) -> np.ndarray | None:
        if self._cap is None:
            return None
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, float(frame_idx))
        ok, frame = self._cap.read()
        return frame if ok else None

    def _set_pixmap_from_bgr(self, frame_bgr: np.ndarray) -> None:
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        qimg = QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888)
        self._frame_pixmap = QPixmap.fromImage(qimg)

    def _on_tick(self) -> None:
        if self.state != "playing" or self.clip is None or self._cap is None:
            self._timer.stop()
            return
        now = time.perf_counter()
        elapsed = now - self._play_t0
        target_idx = self.clip.play_start + int(elapsed * self.clip.fps)
        if target_idx <= self._current_frame_idx:
            return

        end_idx = self.clip.play_end
        last_bgr: np.ndarray | None = None
        while self._current_frame_idx < min(target_idx, end_idx):
            ok, frame = self._cap.read()
            if not ok:
                self._finish_round()
                return
            self._current_frame_idx += 1
            t_frame = transform_frame(frame, self.clip.arena_roi, self.transform)
            last_bgr = t_frame
            cur = self._cursor_xy
            if self._trace is not None:
                self._trace.record_frame(
                    now,
                    self._current_frame_idx,
                    self._current_frame_idx / self.clip.fps,
                    None if cur is None else cur[0],
                    None if cur is None else cur[1],
                )
            if self._video_rec is not None:
                # 逐帧写入录屏；即使极偶然跳帧也能保持完整 30fps 视频流
                self._video_rec.push(t_frame, cur)

        if last_bgr is not None:
            self._set_pixmap_from_bgr(last_bgr)
            self.update()

        if self._current_frame_idx >= end_idx or target_idx > end_idx:
            self._finish_round()

    def _finish_round(self) -> None:
        self._timer.stop()
        self.unsetCursor()
        self.state = "finished"

        video_path_str = ""
        rec_note = ""
        if self._video_rec is not None:
            written, dropped, err = self._video_rec.finish()
            if err:
                rec_note = f"录屏异常：{err}"
            else:
                video_path_str = str(self._video_rec.out_path)
                drop_txt = f"（丢帧 {dropped}）" if dropped else ""
                rec_note = f"视频已录：{self._video_rec.out_path.name}（{written} 帧{drop_txt}）"
            self._video_rec = None

        jsonl_path_str = ""
        summary: dict[str, Any] = {}
        if self._trace is not None:
            out_jsonl = HUMAN_DIR / f"{self._session_stem}.jsonl"
            self._trace.save(out_jsonl)
            jsonl_path_str = str(out_jsonl)
            hdr, move_rows, frame_rows = self._trace.get_split_rows()
            summary = analyze_human.summarize_human_round(hdr, move_rows, frame_rows)
            self._trace = None

        brief = analyze_human.format_round_brief(summary) if summary else "采集完成"
        saved_lines = [f"轨迹已存：{Path(jsonl_path_str).name}" if jsonl_path_str else ""]
        if rec_note:
            saved_lines.append(rec_note)
        self._overlay_title = f"本局完成！  {self.clip.stem if self.clip else ''}  [{TRANSFORM_LABELS.get(self.transform, self.transform)}]"
        self._overlay_body = brief + "\n" + "  |  ".join(s for s in saved_lines if s)
        self._overlay_hint = "[空格] 进入下一局    [R] 重玩本局（新存一条）"
        self.update()
        self.round_finished.emit(summary, jsonl_path_str, video_path_str)

    def _recompute_draw_rect(self) -> None:
        cw = self.clip.width if self.clip else 1366
        ch = self.clip.height if self.clip else 768
        ww = max(1, self.width())
        wh = max(1, self.height())
        scale = min(ww / cw, wh / ch)
        dw = cw * scale
        dh = ch * scale
        ox = (ww - dw) * 0.5
        oy = (wh - dh) * 0.5
        self._draw_rect = QRectF(ox, oy, dw, dh)
        self._draw_scale = scale
        self.scale_changed.emit(int(round(dw)), int(round(dh)), scale)

    def _widget_to_client(self, wx: float, wy: float) -> tuple[float, float]:
        cw = float(self.clip.width if self.clip else 1366)
        ch = float(self.clip.height if self.clip else 768)
        r = self._draw_rect
        if r.width() <= 1 or r.height() <= 1:
            return 0.0, 0.0
        cx = (wx - r.x()) * (cw / r.width())
        cy = (wy - r.y()) * (ch / r.height())
        cx = max(0.0, min(cw - 1.0, cx))
        cy = max(0.0, min(ch - 1.0, cy))
        return cx, cy

    def _client_to_widget(self, cx: float, cy: float) -> QPointF:
        cw = float(self.clip.width if self.clip else 1366)
        ch = float(self.clip.height if self.clip else 768)
        r = self._draw_rect
        wx = r.x() + cx * (r.width() / cw)
        wy = r.y() + cy * (r.height() / ch)
        return QPointF(wx, wy)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._recompute_draw_rect()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        cx, cy = self._widget_to_client(float(pos.x()), float(pos.y()))
        self._cursor_xy = (cx, cy)
        if self.state == "playing" and self._trace is not None and self.clip is not None:
            now = time.perf_counter()
            self._trace.record_move(
                now,
                self._current_frame_idx,
                self._current_frame_idx / self.clip.fps,
                cx,
                cy,
            )
            self.update()
        super().mouseMoveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(14, 16, 20))

        if self._frame_pixmap is not None:
            painter.drawPixmap(self._draw_rect, self._frame_pixmap, QRectF(self._frame_pixmap.rect()))

        if self.state == "playing":
            # 1) 绘制真实绿色瞄准准星（与画布同比例）
            if self._cursor_xy is not None:
                pt = self._client_to_widget(self._cursor_xy[0], self._cursor_xy[1])
                pw = self.crosshair.width * self._draw_scale
                ph = self.crosshair.height * self._draw_scale
                target_r = QRectF(pt.x() - pw * 0.5, pt.y() - ph * 0.5, pw, ph)
                painter.drawPixmap(target_r, self.crosshair.pixmap, QRectF(self.crosshair.pixmap.rect()))

            # 2) 画布最底部极细进度条（远离石盘不干扰视线）
            if self.clip is not None:
                span = max(1, self.clip.play_end - self.clip.play_start)
                frac = max(0.0, min(1.0, (self._current_frame_idx - self.clip.play_start) / span))
                bar_y = self._draw_rect.bottom() - 4.0
                painter.fillRect(QRectF(self._draw_rect.left(), bar_y, self._draw_rect.width(), 4.0), QColor(0, 0, 0, 120))
                painter.fillRect(
                    QRectF(self._draw_rect.left(), bar_y, self._draw_rect.width() * frac, 4.0),
                    QColor(72, 224, 120, 220),
                )

            # 3) 左上角极简录制标记（位于石盘外）
            if self._record_video_enabled:
                badge = QRectF(self._draw_rect.left() + 12, self._draw_rect.top() + 10, 76, 24)
                painter.setBrush(QColor(0, 0, 0, 145))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(badge, 6, 6)
                painter.setBrush(QColor(235, 64, 64))
                painter.drawEllipse(QPointF(badge.left() + 14, badge.center().y()), 5, 5)
                painter.setPen(QColor(245, 245, 245))
                painter.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold))
                painter.drawText(badge.adjusted(24, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, "REC")
        else:
            self._paint_overlay_card(painter)

        painter.end()

    def _paint_overlay_card(self, painter: QPainter) -> None:
        card_w = min(self.width() - 48, 780)
        card_h = 190
        cx = (self.width() - card_w) * 0.5
        cy = (self.height() - card_h) * 0.5
        card = QRectF(cx, cy, card_w, card_h)

        painter.setBrush(QColor(15, 19, 26, 215))
        painter.setPen(QPen(QColor(82, 200, 125, 190), 1.5))
        painter.drawRoundedRect(card, 12, 12)

        painter.setPen(QColor(240, 248, 242))
        painter.setFont(QFont("Microsoft YaHei UI", 13, QFont.Weight.Bold))
        painter.drawText(card.adjusted(24, 18, -24, -125), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._overlay_title)

        painter.setPen(QColor(210, 218, 226))
        painter.setFont(QFont("Microsoft YaHei UI", 10))
        painter.drawText(
            card.adjusted(24, 58, -24, -52),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
            self._overlay_body,
        )

        painter.setPen(QColor(115, 238, 155))
        painter.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold))
        painter.drawText(card.adjusted(24, 142, -24, -12), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._overlay_hint)


class HumanCollectorWindow(QMainWindow):
    """测谎小游戏真人轨迹采集与录屏主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MapleTool 测谎小游戏 — 真人鼠标轨迹采集 & 手玩录屏")
        self.crosshair = CrosshairAsset(CURSOR_DIR)

        self._clips: list[CleanClip] = []
        self._played_counts: dict[tuple[str, str], int] = {}
        self._total_sessions = 0
        self._queue: list[tuple[CleanClip, str]] = []
        self._queue_idx = 0
        self._clean_worker: CleanWorkerThread | None = None

        self._build_ui()
        self._apply_initial_window_size()
        self._reload_library(reset_queue=True)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # 顶栏 1：操作按钮与统计
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.lbl_status = QLabel("加载中...", self)
        self.lbl_status.setStyleSheet("font-weight: 600; padding: 2px 4px;")
        self.lbl_scale = QLabel("画布: 1366×768 (100%)", self)
        self.lbl_scale.setStyleSheet("color: #666; padding: 2px 4px;")

        self.btn_clean = QPushButton("生成去准星素材", self)
        self.btn_start = QPushButton("开始 / 下一局 (Space)", self)
        self.btn_replay = QPushButton("重玩本局 (R)", self)
        self.btn_abort = QPushButton("放弃 (Esc)", self)
        self.btn_report = QPushButton("查看真人 vs 算法报告", self)
        self.btn_open_dir = QPushButton("打开保存目录", self)

        self.btn_clean.clicked.connect(self._on_generate_clean)
        self.btn_start.clicked.connect(self._on_start_or_next)
        self.btn_replay.clicked.connect(self._on_replay)
        self.btn_abort.clicked.connect(self._on_abort)
        self.btn_report.clicked.connect(self._on_open_report)
        self.btn_open_dir.clicked.connect(self._on_open_dir)
        for btn in (
            self.btn_clean,
            self.btn_start,
            self.btn_replay,
            self.btn_abort,
            self.btn_report,
            self.btn_open_dir,
        ):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        row1.addWidget(self.lbl_status)
        row1.addWidget(self.lbl_scale)
        row1.addStretch(1)
        row1.addWidget(self.btn_clean)
        row1.addWidget(self.btn_start)
        row1.addWidget(self.btn_replay)
        row1.addWidget(self.btn_abort)
        row1.addWidget(self.btn_report)
        row1.addWidget(self.btn_open_dir)
        root.addLayout(row1)

        # 顶栏 2：采集与录屏选项 + 实时进度条文字
        row2 = QHBoxLayout()
        row2.setSpacing(14)
        self.chk_augment = QCheckBox("4向镜像防背板（15→60局）", self)
        self.chk_augment.setChecked(True)
        self.chk_augment.toggled.connect(self._on_augment_toggled)

        self.chk_record_video = QCheckBox("同时录制手玩视频 (.avi)", self)
        self.chk_record_video.setChecked(True)

        self.chk_overlay_crosshair = QCheckBox("录像叠画我的绿准星", self)
        self.chk_overlay_crosshair.setChecked(True)
        self.chk_record_video.toggled.connect(self.chk_overlay_crosshair.setEnabled)

        self.chk_with_yolo = QCheckBox("生成素材时跑 YOLO 提取目标", self)
        self.chk_with_yolo.setChecked(True)
        for chk in (
            self.chk_augment,
            self.chk_record_video,
            self.chk_overlay_crosshair,
            self.chk_with_yolo,
        ):
            chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.lbl_progress = QLabel("", self)
        self.lbl_progress.setStyleSheet("color: #1f7a44;")

        row2.addWidget(self.chk_augment)
        row2.addWidget(self.chk_record_video)
        row2.addWidget(self.chk_overlay_crosshair)
        row2.addWidget(self.chk_with_yolo)
        row2.addStretch(1)
        row2.addWidget(self.lbl_progress)
        root.addLayout(row2)

        # 主画布
        self.canvas = GameCanvas(self.crosshair, self)
        self.canvas.round_finished.connect(self._on_round_finished)
        self.canvas.round_aborted.connect(self._on_round_aborted)
        self.canvas.scale_changed.connect(self._on_scale_changed)
        root.addWidget(self.canvas, 1)

    def _apply_initial_window_size(self) -> None:
        # 优先让画布正好呈现 1:1 的 1366×768，如果屏幕逻辑分辨率较小则自适应留边
        screen = QGuiApplication.primaryScreen()
        target_w, target_h = 1366 + 16, 768 + 86
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(target_w, avail.width() - 24)
            h = min(target_h, avail.height() - 36)
            self.resize(w, h)
        else:
            self.resize(target_w, target_h)

    def _reload_library(self, *, reset_queue: bool) -> None:
        self._clips = discover_clean_clips(CLEAN_DIR)
        raw_cnt = count_raw_videos(RAW_DIR)
        sessions = discover_human_sessions(HUMAN_DIR)
        self._total_sessions = len(sessions)
        self._played_counts = count_played_combos(sessions)

        unique_combos = len(self._played_counts)
        total_combos = len(self._clips) * (4 if self.chk_augment.isChecked() else 1)
        self.lbl_status.setText(
            f"干净素材: {len(self._clips)}/{raw_cnt} 局  |  已采集: {self._total_sessions} 局"
            + (f"（覆盖 {unique_combos}/{total_combos} 变体）" if total_combos else "")
        )

        if not self._clips:
            self._queue.clear()
            self._queue_idx = 0
            self.canvas.set_empty(raw_cnt)
            self._sync_buttons()
            return

        if reset_queue or not self._queue:
            self._queue = build_round_queue(
                self._clips, self._played_counts, augment=self.chk_augment.isChecked()
            )
            self._queue_idx = 0
            self._load_current_queue_item()
        self._sync_buttons()

    def _load_current_queue_item(self) -> None:
        if not self._queue:
            return
        if self._queue_idx >= len(self._queue):
            self._queue = build_round_queue(
                self._clips, self._played_counts, augment=self.chk_augment.isChecked()
            )
            self._queue_idx = 0
        clip, transform = self._queue[self._queue_idx]
        self.canvas.load_round(
            clip,
            transform,
            round_index=self._total_sessions + 1,
            total_played=self._total_sessions,
        )
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        playing = self.canvas.state == "playing"
        has_clips = bool(self._clips)
        cleaning = self._clean_worker is not None and self._clean_worker.isRunning()
        self.btn_clean.setEnabled(not playing and not cleaning)
        self.btn_start.setEnabled(has_clips and not playing and not cleaning)
        self.btn_replay.setEnabled(has_clips and not cleaning)
        self.btn_abort.setEnabled(playing)
        self.chk_augment.setEnabled(not playing)
        self.chk_record_video.setEnabled(not playing)
        self.chk_overlay_crosshair.setEnabled(not playing and self.chk_record_video.isChecked())

    def _on_scale_changed(self, dw: int, dh: int, scale: float) -> None:
        pct = int(round(scale * 100))
        color = "#1f7a44" if 98 <= pct <= 102 else "#b36b00"
        self.lbl_scale.setStyleSheet(f"color: {color}; padding: 2px 4px;")
        self.lbl_scale.setText(f"画布: {dw}×{dh} ({pct}%)")

    def _on_augment_toggled(self, _checked: bool) -> None:
        if self.canvas.state != "playing":
            self._reload_library(reset_queue=True)

    def _on_generate_clean(self) -> None:
        if self._clean_worker is not None and self._clean_worker.isRunning():
            return
        raw_cnt = count_raw_videos(RAW_DIR)
        if raw_cnt == 0:
            QMessageBox.information(self, "没有原始录像", f"未在 {RAW_DIR} 找到 .avi 原始测谎录像。")
            return
        self.lbl_progress.setText("正在生成去准星素材，请稍候...")
        self._clean_worker = CleanWorkerThread(
            with_yolo=self.chk_with_yolo.isChecked(), preview=True, parent=self
        )
        self._clean_worker.progress_msg.connect(self.lbl_progress.setText)
        self._clean_worker.finished_ok.connect(self._on_clean_finished)
        self._clean_worker.start()
        self._sync_buttons()

    def _on_clean_finished(self, count: int, err: str) -> None:
        self._clean_worker = None
        if err:
            self.lbl_progress.setText(f"生成失败：{err}")
            QMessageBox.warning(self, "素材生成失败", err)
        else:
            self.lbl_progress.setText(f"去准星素材已就绪（共 {count} 局，对比预览在 lie-clean/previews/）")
        self._reload_library(reset_queue=True)

    def _on_start_or_next(self) -> None:
        if not self._clips or self.canvas.state == "playing":
            return
        if self.canvas.state == "finished":
            self._queue_idx += 1
            self._load_current_queue_item()
        ok = self.canvas.start_round(
            record_video=self.chk_record_video.isChecked(),
            overlay_crosshair=self.chk_overlay_crosshair.isChecked(),
        )
        if ok:
            self.lbl_progress.setText("采集中... 按 Esc 可放弃本局，按 R 可重玩")
        self._sync_buttons()

    def _on_replay(self) -> None:
        if not self._clips:
            return
        if self.canvas.state == "playing":
            self.canvas.abort_if_playing(emit_signal=False)
        self._load_current_queue_item()
        self.lbl_progress.setText("已重置本局，按空格重新开始")
        self._sync_buttons()

    def _on_next_clip(self) -> None:
        if not self._clips or self.canvas.state == "playing":
            return
        self._queue_idx += 1
        self._load_current_queue_item()
        self.lbl_progress.setText("已切换下一局，按空格开始")

    def _on_abort(self) -> None:
        self.canvas.abort_if_playing(emit_signal=True)

    def _on_round_aborted(self) -> None:
        self.lbl_progress.setText("已放弃本局，未保存")
        self._sync_buttons()

    def _on_round_finished(self, _summary: dict, jsonl_path: str, video_path: str) -> None:
        self._reload_library(reset_queue=False)
        msg = f"已保存 {Path(jsonl_path).name}" if jsonl_path else "本局完成"
        if video_path:
            msg += f" + {Path(video_path).name}"
        self.lbl_progress.setText(msg)
        self._sync_buttons()

    def _on_open_report(self) -> None:
        dlg = ReportDialog(self)
        dlg.exec()

    def _on_open_dir(self) -> None:
        HUMAN_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(HUMAN_DIR))  # type: ignore[attr-defined]
        except OSError:
            QMessageBox.information(self, "保存目录", str(HUMAN_DIR))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Space:
            self._on_start_or_next()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            if self.canvas.state == "playing":
                self._on_abort()
                event.accept()
                return
        if key == Qt.Key.Key_R:
            self._on_replay()
            event.accept()
            return
        if key == Qt.Key.Key_N and self.canvas.state != "playing":
            self._on_next_clip()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        if self._clean_worker is not None and self._clean_worker.isRunning():
            reply = QMessageBox.question(
                self,
                "素材仍在生成中",
                "去准星素材还在后台处理中，确定现在关闭吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._clean_worker.terminate()
            self._clean_worker.wait(2000)
        self.canvas.shutdown()
        super().closeEvent(event)


def main() -> int:
    # 关闭高频鼠标事件压缩，完整保留真实鼠标 125~1000Hz 原始微动回报
    try:
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_CompressHighFrequencyEvents, False)
    except AttributeError:
        pass
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = HumanCollectorWindow()
    win.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
