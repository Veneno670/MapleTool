"""纯 Python + NumPy 单元测试：验证测谎真人采集链路核心逻辑（变换、队列、落盘、对比分析）。"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from scripts.lie_human import analyze_human
from scripts.lie_human.session_io import (
    CleanClip,
    HumanTraceRecorder,
    build_round_queue,
    count_played_combos,
    discover_clean_clips,
    discover_human_sessions,
    make_session_stem,
)
from scripts.lie_human.transforms import TRANSFORMS, point_in_roi, transform_frame, transform_point


class TestTransforms:
    def test_point_involution_and_exact_corners(self):
        roi = (300, 120, 760, 500)
        x0, y0, w, h = roi
        pts = [(300.0, 120.0), (1059.0, 619.0), (512.5, 341.25), (679.5, 369.5)]
        for mode in TRANSFORMS:
            for x, y in pts:
                tx, ty = transform_point(x, y, roi, mode)
                bx, by = transform_point(tx, ty, roi, mode)
                assert math.isclose(bx, x, abs_tol=1e-9)
                assert math.isclose(by, y, abs_tol=1e-9)

        assert transform_point(x0, y0, roi, "flip_h") == (x0 + w - 1.0, float(y0))
        assert transform_point(x0, y0, roi, "flip_v") == (float(x0), y0 + h - 1.0)
        assert transform_point(x0, y0, roi, "rot180") == (x0 + w - 1.0, y0 + h - 1.0)
        assert transform_point(12.3, 45.6, None, "rot180") == (12.3, 45.6)

        with pytest.raises(ValueError):
            transform_point(0.0, 0.0, roi, "rot90")

    def test_frame_transform_matches_point_and_preserves_outside_roi(self):
        frame = np.arange(40 * 60 * 3, dtype=np.uint8).reshape(40, 60, 3)
        roi = (10, 8, 25, 18)  # x in [10, 34], y in [8, 25]
        x0, y0, w, h = roi
        sample_px = (14, 11)
        outside_px = (3, 5)

        for mode in TRANSFORMS:
            out = transform_frame(frame, roi, mode)
            back = transform_frame(out, roi, mode)
            assert np.array_equal(back, frame)
            # ROI 外部像素严格保持不变
            assert np.array_equal(out[outside_px[1], outside_px[0]], frame[outside_px[1], outside_px[0]])
            # ROI 内部像素位置与 transform_point 严格一致
            tx, ty = transform_point(sample_px[0], sample_px[1], roi, mode)
            assert np.array_equal(out[int(round(ty)), int(round(tx))], frame[sample_px[1], sample_px[0]])

    def test_point_in_roi_boundaries(self):
        roi = (10, 20, 30, 40)
        assert point_in_roi(10, 20, roi)
        assert point_in_roi(39.9, 59.9, roi)
        assert not point_in_roi(9.9, 20, roi)
        assert not point_in_roi(40, 20, roi)
        assert not point_in_roi(10, 60, roi)
        assert point_in_roi(-5, -5, None)


class TestSessionIO:
    @staticmethod
    def _write_fake_clean_clip(clean_dir: Path, stem: str, frames: int = 300) -> Path:
        avi = clean_dir / f"{stem}.avi"
        avi.write_bytes(b"RIFFFAKEAVI")
        meta = {
            "schema_version": 1,
            "source_video": f"{stem}.avi",
            "matched_mouse_trace": f"{stem}-000001.jsonl",
            "width": 1366,
            "height": 768,
            "fps": 30.0,
            "frames": frames,
            "arena_roi": [304, 117, 758, 496],
            "active_start": 60,
            "active_end": 260,
            "has_targets": True,
            "targets": [[680.0, 360.0] if 60 <= i <= 260 else None for i in range(frames)],
            "modes": ["COUNTDOWN" if 60 <= i < 90 else ("TRACKING" if 90 <= i <= 260 else None) for i in range(frames)],
        }
        jp = clean_dir / f"{stem}.json"
        jp.write_text(json.dumps(meta), encoding="utf-8")
        return jp

    def test_discover_and_queue_anti_memorization(self, tmp_path: Path):
        clean_dir = tmp_path / "lie-clean"
        clean_dir.mkdir()
        self._write_fake_clean_clip(clean_dir, "20261201-010000")
        self._write_fake_clean_clip(clean_dir, "20261201-020000")
        # 缺少 .avi 的孤立 .json 应被忽略
        (clean_dir / "orphan.json").write_text(json.dumps({"frames": 100}), encoding="utf-8")

        clips = discover_clean_clips(clean_dir)
        assert len(clips) == 2
        assert clips[0].play_start == 60 - 24
        assert clips[0].play_end == 260 + 15

        # 未玩过的组合应排在已玩过组合前面
        played = {("20261201-010000.avi", "none"): 2, ("20261201-020000.avi", "flip_h"): 1}
        q = build_round_queue(clips, played, augment=True, seed=42)
        assert len(q) == 8
        assert (q[-1][0].source_name, q[-1][1]) == ("20261201-010000.avi", "none")
        assert (q[-2][0].source_name, q[-2][1]) == ("20261201-020000.avi", "flip_h")

        q_no_aug = build_round_queue(clips, played, augment=False, seed=7)
        assert len(q_no_aug) == 2
        assert all(m == "none" for _c, m in q_no_aug)
        assert q_no_aug[0][0].source_name == "20261201-020000.avi"

    def test_trace_recorder_save_and_discover(self, tmp_path: Path):
        clean_dir = tmp_path / "lie-clean"
        human_dir = tmp_path / "lie-human"
        clean_dir.mkdir()
        self._write_fake_clean_clip(clean_dir, "20261201-030000", frames=150)
        clip = discover_clean_clips(clean_dir)[0]

        stem = make_session_stem(clip.stem, "flip_h", now=datetime(2026, 12, 3, 21, 0, 0))
        assert stem == "20261203-210000_20261201-030000_flip_h"

        rec = HumanTraceRecorder(
            clip,
            "flip_h",
            recorded_video_name=f"{stem}.avi",
            crosshair_overlay_in_video=True,
            canvas_scale=1.0,
        )
        rec.start(100.0)
        # 在 flip_h 下把光标放到 display_target 处，逆映射回 orig 必须严格等于原 target [680, 360]
        dx_t, dy_t = transform_point(680.0, 360.0, clip.arena_roi, "flip_h")
        m1 = rec.record_move(100.008, 90, 3.0, dx_t, dy_t)
        m2 = rec.record_move(100.016, 90, 3.0, dx_t + 3.0, dy_t - 2.0)
        f1 = rec.record_frame(100.033, 90, 3.0, dx_t, dy_t)

        assert math.isclose(m1["orig_x"], 680.0, abs_tol=1e-2)
        assert math.isclose(m1["orig_y"], 360.0, abs_tol=1e-2)
        assert math.isclose(m2["dt_ms"], 8.0, abs_tol=1e-2)
        assert math.isclose(m2["dx"], 3.0, abs_tol=1e-2)
        assert f1["target"] == [680.0, 360.0]
        assert f1["mode"] == "TRACKING"
        assert math.isclose(f1["orig_x"], 680.0, abs_tol=1e-2)

        out_path = human_dir / f"{stem}.jsonl"
        rec.save(out_path)
        assert out_path.exists()
        assert not out_path.with_suffix(".jsonl.tmp").exists()

        sessions = discover_human_sessions(human_dir)
        assert len(sessions) == 1
        assert sessions[0]["transform"] == "flip_h"
        assert count_played_combos(sessions) == {("20261201-030000.avi", "flip_h"): 1}


class TestAnalyzeHuman:
    @staticmethod
    def _build_l_shape_target(t: float) -> tuple[float, float]:
        """0~1s 静止倒计时，1~4s 向右 200px/s，4~7s 向下 200px/s（90° 急转），7~10s 向左 200px/s。"""
        if t < 1.0:
            return 450.0, 220.0
        if t < 4.0:
            return 450.0 + 200.0 * (t - 1.0), 220.0
        if t < 7.0:
            return 1050.0, 220.0 + 200.0 * (t - 4.0)
        return 1050.0 - 200.0 * (t - 7.0), 820.0

    def _write_synthetic_human(self, path: Path, *, lag_s: float = 0.12, overshoot_px: float = 18.0) -> None:
        """生成 125Hz 真人手玩合成轨迹（带滞后、拐点惯性过冲与 3Hz 修正微调）。"""
        header = {
            "kind": "header",
            "schema_version": 1,
            "source_video": "20261201-045021.avi",
            "transform": "none",
            "active_start": 0,
            "active_end": 300,
            "has_targets": True,
        }

        def human_pos(t: float) -> tuple[float, float]:
            # 基础追踪滞后 lag_s
            tx, ty = self._build_l_shape_target(max(0.0, t - lag_s))
            # 在 t=4s 拐点后叠加一段短暂的向右过冲惯性
            if 4.0 < t < 4.35:
                phase = math.sin(math.pi * (t - 4.0) / 0.35)
                tx += overshoot_px * phase
            # 叠加轻微 3Hz 人手修正微动（纵向与侧向）
            tx += 2.5 * math.sin(2.0 * math.pi * 3.0 * t)
            ty += 4.0 * math.cos(2.0 * math.pi * 2.5 * t)
            return tx, ty

        lines = [json.dumps(header)]
        # 125Hz move 事件
        prev_x, prev_y = human_pos(0.0)
        dt_m = 1.0 / 125.0
        for k in range(1, int(10.0 / dt_m)):
            t = k * dt_m
            x, y = human_pos(t)
            lines.append(
                json.dumps(
                    {
                        "kind": "move",
                        "t": round(t, 5),
                        "dt_ms": round(dt_m * 1000.0, 3),
                        "frame": int(t * 30.0),
                        "video_t": round(t, 4),
                        "x": round(x, 2),
                        "y": round(y, 2),
                        "dx": round(x - prev_x, 2),
                        "dy": round(y - prev_y, 2),
                        "orig_x": round(x, 2),
                        "orig_y": round(y, 2),
                        "in_arena": True,
                    }
                )
            )
            prev_x, prev_y = x, y

        # 30Hz frame 快照
        for f in range(300):
            t = f / 30.0
            cx, cy = human_pos(t)
            tx, ty = self._build_l_shape_target(t)
            lines.append(
                json.dumps(
                    {
                        "kind": "frame",
                        "t": round(t, 5),
                        "frame": f,
                        "video_t": round(t, 4),
                        "x": round(cx, 2),
                        "y": round(cy, 2),
                        "orig_x": round(cx, 2),
                        "orig_y": round(cy, 2),
                        "in_arena": True,
                        "target": [round(tx, 2), round(ty, 2)],
                        "mode": "COUNTDOWN" if t < 1.0 else "TRACKING",
                    }
                )
            )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _write_synthetic_bot(self, path: Path, *, lag_s: float = 0.03) -> None:
        """生成 60Hz 算法轨迹（贴紧目标、低滞后、小步长）。"""
        lines = [json.dumps({"backend": "Esp32Mouse"})]
        dt = 1.0 / 60.0
        prev_s = [450, 220]
        for k in range(int(10.0 / dt)):
            t = k * dt
            tx, ty = self._build_l_shape_target(t)
            sx, sy = self._build_l_shape_target(max(0.0, t - lag_s))
            scr = [int(round(sx)) + 200, int(round(sy)) + 100]
            moved = scr != prev_s
            lines.append(
                json.dumps(
                    {
                        "t": round(1000.0 + t, 4),
                        "send_ms": 0.1 if moved else 0.0,
                        "target": [round(tx, 1), round(ty, 1)],
                        "smoothed": [round(sx, 1), round(sy, 1)],
                        "screen": scr,
                        "cursor": prev_s,
                        "moved": moved,
                        "spread": 5.0 if t >= 1.0 else 0.0,
                        "conf": 0.9,
                    }
                )
            )
            prev_s = scr
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_human_vs_bot_metrics_and_report(self, tmp_path: Path):
        h_dir = tmp_path / "lie-human"
        m_dir = tmp_path / "lie-mouse"
        h_dir.mkdir()
        m_dir.mkdir()

        h_file = h_dir / "20261203-210000_clip1_none.jsonl"
        b_file = m_dir / "20261201-045038-581262.jsonl"
        self._write_synthetic_human(h_file, lag_s=0.12, overshoot_px=18.0)
        self._write_synthetic_bot(b_file, lag_s=0.03)

        hdr, moves, frames = analyze_human.load_human_jsonl(h_file)
        h_sum = analyze_human.summarize_human_round(hdr, moves, frames)
        b_sum = analyze_human.summarize_bot_jsonl(b_file, only_clean_follow=True)
        assert b_sum is not None

        # 真人 125Hz vs 算法 <=60Hz
        assert h_sum["raw_hz"] is not None and h_sum["raw_hz"] > 90.0
        assert b_sum["raw_hz"] is not None and b_sum["raw_hz"] <= 65.0

        # 纵向滞后：真人 lag=0.12s * 200px/s ≈ -24px，算法 lag=0.03s * 200px/s ≈ -6px
        assert h_sum["lon_p50"] is not None and h_sum["lon_p50"] < -15.0
        assert b_sum["lon_p50"] is not None and -12.0 < b_sum["lon_p50"] < 0.0
        assert h_sum["dev_p50"] > b_sum["dev_p50"]

        # 两个 90° 急转弯均应被检出，且真人过冲 & 反应延迟均大于算法
        assert h_sum["turn_count"] >= 2
        assert h_sum["turn_overshoot_p50"] is not None and h_sum["turn_overshoot_p50"] > 5.0
        assert h_sum["turn_reaction_ms_p50"] is not None and h_sum["turn_reaction_ms_p50"] >= 60.0

        # 频谱三段能量占比应有效且之和不超过 100.5%
        spec_sum = (h_sum["spec_low_pct"] or 0.0) + (h_sum["spec_mid_pct"] or 0.0) + (h_sum["spec_high_pct"] or 0.0)
        assert 20.0 < spec_sum <= 100.5

        # 报告格式化与单局摘要
        brief = analyze_human.format_round_brief(h_sum)
        assert "偏差 dev" in brief and "滞后" in brief
        report = analyze_human.format_report(h_dir, m_dir)
        assert "真人采集样本：1 局" in report
        assert "算法对照样本：1 局" in report
        assert "关键差异与拟人化调参线索" in report

    def test_empty_human_dir_report_is_graceful(self, tmp_path: Path):
        report = analyze_human.format_report(tmp_path / "empty_h", tmp_path / "empty_m")
        assert "尚无真人采集样本" in report
