"""测谎小游戏真人轨迹 vs 算法轨迹对比分析工具（纯 Python + NumPy）。

指标体系覆盖人类视觉-运动追踪的关键特征：
1. 原始鼠标输入流：回报率 (Hz)、事件间隔 dt (p50/p90)、单步像素分布 (1px / 2px / 3-5px / >5px)
2. 追踪几何误差（统一 30Hz 网格）：总偏差 dev (p50/p90/p95)、沿运动方向纵向滞后/超前 lon、垂直侧向偏移 lat、路径比 P/T
3. 拐点动力学：急转弯 (>45°) 后的过冲距离 (px) 与转向反应延迟 (ms)
4. 平滑度与微动抖动：方向反转率 (rev%)、X/Y 轴折返率、1-2px 微抖折返率、速度/加速度分位
5. 速度频谱能量分布（30Hz 重采样 FFT）：主追踪带 (0.5-2Hz)、人类修正子动作带 (2-5Hz)、高频抖动带 (>6Hz)
6. 局间离散度（跨局标准差）：衡量手玩自然波动幅度 vs 算法一致性

用法：
    python -m scripts.lie_human.analyze_human             # 输出真人 vs 近期 clean_follow 算法对比报告
    python -m scripts.lie_human.analyze_human --all-bot   # 包含所有历史 lie-mouse 轨迹
    python -m scripts.lie_human.analyze_human --json      # 输出结构化 JSON 供后续调参脚本读取
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.lie_human.session_io import HUMAN_DIR, MOUSE_DIR


def _pct(arr: np.ndarray, q: float) -> float | None:
    if arr.size == 0:
        return None
    return round(float(np.percentile(arr, q)), 2)


def _mean(arr: np.ndarray) -> float | None:
    if arr.size == 0:
        return None
    return round(float(np.mean(arr)), 2)


def _median_and_std(vals: list[float | None]) -> tuple[float | None, float | None]:
    clean = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not clean:
        return None, None
    arr = np.asarray(clean, dtype=np.float64)
    med = round(float(np.median(arr)), 2)
    sd = round(float(np.std(arr)), 2) if arr.size >= 2 else 0.0
    return med, sd


def load_human_jsonl(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """读取单局真人采集 .jsonl，分离 header / move / frame 三类记录。"""
    header: dict[str, Any] = {}
    moves: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            kind = rec.get("kind")
            if kind == "header":
                header = rec
            elif kind == "move":
                moves.append(rec)
            elif kind == "frame":
                frames.append(rec)
    return header, moves, frames


def _compute_raw_stream_metrics(t: np.ndarray, x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """基于原始鼠标事件流 (t, x, y) 计算采样频率、单步分布与方向反转指标。"""
    out: dict[str, Any] = {
        "raw_hz": None,
        "dt_p50_ms": None,
        "dt_p90_ms": None,
        "dt_p95_ms": None,
        "step_1px_pct": None,
        "step_2px_pct": None,
        "step_3_5px_pct": None,
        "step_gt5px_pct": None,
        "step_p50_px": None,
        "step_p90_px": None,
        "rev_pct": None,
        "rev_x_pct": None,
        "rev_y_pct": None,
        "micro_flip_pct": None,
    }
    if t.size < 3:
        return out

    dt = np.diff(t)
    dx = np.diff(x)
    dy = np.diff(y)
    dist = np.hypot(dx, dy)

    moved_mask = dist > 1e-6
    # 活跃采样率：以发生位移的事件数除以总持续时间
    span = float(t[-1] - t[0])
    if span > 0.05:
        out["raw_hz"] = round(float(np.count_nonzero(moved_mask)) / span, 1)

    dt_ms = dt * 1000.0
    valid_dt = dt_ms[(dt_ms > 0.05) & (dt_ms <= 250.0) & moved_mask]
    if valid_dt.size > 0:
        out["dt_p50_ms"] = _pct(valid_dt, 50)
        out["dt_p90_ms"] = _pct(valid_dt, 90)
        out["dt_p95_ms"] = _pct(valid_dt, 95)

    steps = dist[moved_mask]
    if steps.size > 0:
        n = float(steps.size)
        out["step_1px_pct"] = round(100.0 * float(np.count_nonzero(steps <= 1.5)) / n, 1)
        out["step_2px_pct"] = round(100.0 * float(np.count_nonzero((steps > 1.5) & (steps <= 2.5))) / n, 1)
        out["step_3_5px_pct"] = round(100.0 * float(np.count_nonzero((steps > 2.5) & (steps <= 5.5))) / n, 1)
        out["step_gt5px_pct"] = round(100.0 * float(np.count_nonzero(steps > 5.5)) / n, 1)
        out["step_p50_px"] = _pct(steps, 50)
        out["step_p90_px"] = _pct(steps, 90)

    mdx = dx[moved_mask]
    mdy = dy[moved_mask]
    mdist = dist[moved_mask]
    if mdx.size >= 2:
        dots = mdx[1:] * mdx[:-1] + mdy[1:] * mdy[:-1]
        rev = dots < 0.0
        out["rev_pct"] = round(100.0 * float(np.mean(rev)), 2)
        micro = rev & (np.maximum(mdist[1:], mdist[:-1]) <= 2.5)
        out["micro_flip_pct"] = round(100.0 * float(np.mean(micro)), 2)

        nx = mdx[np.abs(mdx) >= 0.5]
        if nx.size >= 2:
            out["rev_x_pct"] = round(100.0 * float(np.mean((nx[1:] * nx[:-1]) < 0.0)), 2)
        ny = mdy[np.abs(mdy) >= 0.5]
        if ny.size >= 2:
            out["rev_y_pct"] = round(100.0 * float(np.mean((ny[1:] * ny[:-1]) < 0.0)), 2)

    return out


def _resample_uniform(t: np.ndarray, xy: np.ndarray, hz: float = 30.0) -> tuple[np.ndarray, np.ndarray]:
    """将不等间隔二维轨迹重采样到严格均匀时间网格（默认 30Hz）。"""
    if t.size < 2 or t[-1] - t[0] < 2.0 / hz:
        return np.empty(0, dtype=np.float64), np.empty((0, 2), dtype=np.float64)
    # 去除非严格递增时间戳，避免 np.interp 异常
    order = np.argsort(t, kind="mergesort")
    ts = t[order]
    pts = xy[order]
    # 合并相同时间戳（取最后一条）
    keep = np.concatenate([np.diff(ts) > 1e-6, [True]])
    ts = ts[keep]
    pts = pts[keep]
    if ts.size < 2:
        return np.empty(0, dtype=np.float64), np.empty((0, 2), dtype=np.float64)

    n = int(math.floor((ts[-1] - ts[0]) * hz)) + 1
    grid = ts[0] + np.arange(n, dtype=np.float64) / hz
    rx = np.interp(grid, ts, pts[:, 0])
    ry = np.interp(grid, ts, pts[:, 1])
    return grid, np.column_stack([rx, ry])


def _compute_kinematics_and_spectrum(t: np.ndarray, xy: np.ndarray, hz: float = 30.0) -> dict[str, Any]:
    """在统一 30Hz 网格上计算速度/加速度分位及频谱三段能量占比。"""
    out: dict[str, Any] = {
        "speed_p50": None,
        "speed_p90": None,
        "accel_p90": None,
        "accel_p95": None,
        "spec_low_pct": None,
        "spec_mid_pct": None,
        "spec_high_pct": None,
    }
    grid, pts = _resample_uniform(t, xy, hz=hz)
    if grid.size < 16:
        return out

    dt = 1.0 / hz
    vel = np.diff(pts, axis=0) / dt
    spd = np.hypot(vel[:, 0], vel[:, 1])
    moving_spd = spd[spd >= 10.0]
    if moving_spd.size > 0:
        out["speed_p50"] = _pct(moving_spd, 50)
        out["speed_p90"] = _pct(moving_spd, 90)
    elif spd.size > 0:
        out["speed_p50"] = _pct(spd, 50)
        out["speed_p90"] = _pct(spd, 90)

    if vel.shape[0] >= 3:
        acc_vec = np.diff(vel, axis=0) / dt
        acc = np.hypot(acc_vec[:, 0], acc_vec[:, 1])
        out["accel_p90"] = _pct(acc, 90)
        out["accel_p95"] = _pct(acc, 95)

    # 速度模长序列的 FFT 功率谱（去均值 + Hann 窗）
    if spd.size >= 32:
        sig = spd - float(np.mean(spd))
        win = np.hanning(sig.size)
        spec = np.fft.rfft(sig * win)
        power = (spec.real ** 2 + spec.imag ** 2)
        freqs = np.fft.rfftfreq(sig.size, d=dt)
        band_total = float(np.sum(power[freqs >= 0.5]))
        if band_total > 1e-9:
            p_low = float(np.sum(power[(freqs >= 0.5) & (freqs < 2.0)]))
            p_mid = float(np.sum(power[(freqs >= 2.0) & (freqs < 5.0)]))
            p_high = float(np.sum(power[freqs >= 6.0]))
            out["spec_low_pct"] = round(100.0 * p_low / band_total, 1)
            out["spec_mid_pct"] = round(100.0 * p_mid / band_total, 1)
            out["spec_high_pct"] = round(100.0 * p_high / band_total, 1)

    return out


def _compute_tracking_metrics(
    t: np.ndarray,
    cursor_xy: np.ndarray,
    target_xy: np.ndarray,
    *,
    hz: float = 30.0,
) -> dict[str, Any]:
    """基于对齐的光标与目标序列计算 dev / lon / lat / path_ratio 与拐点过冲/反应延迟。"""
    out: dict[str, Any] = {
        "tracking_frames": 0,
        "dev_p50": None,
        "dev_p90": None,
        "dev_p95": None,
        "dev_mean": None,
        "lon_p10": None,
        "lon_p50": None,
        "lon_p90": None,
        "lat_p50": None,
        "lat_p90": None,
        "path_ratio": None,
        "turn_count": 0,
        "turn_overshoot_p50": None,
        "turn_overshoot_p90": None,
        "turn_reaction_ms_p50": None,
    }
    if t.size < 10:
        return out

    grid_c, c_pts = _resample_uniform(t, cursor_xy, hz=hz)
    grid_t, t_pts = _resample_uniform(t, target_xy, hz=hz)
    n = min(grid_c.size, grid_t.size)
    if n < 10:
        return out
    c_pts = c_pts[:n]
    t_pts = t_pts[:n]
    dt = 1.0 / hz

    # 用前后 2 帧（±66ms）中心差分估计目标速度，抑制单帧检测抖动
    k = 2
    if n <= 2 * k + 2:
        return out
    tv = np.zeros_like(t_pts)
    tv[k:-k] = (t_pts[2 * k :] - t_pts[: -2 * k]) / (2 * k * dt)
    tv[:k] = tv[k]
    tv[-k:] = tv[-k - 1]
    t_spd = np.hypot(tv[:, 0], tv[:, 1])

    moving = t_spd >= 35.0
    if int(np.count_nonzero(moving)) < 8:
        return out

    err = c_pts - t_pts
    dev = np.hypot(err[:, 0], err[:, 1])
    dev_m = dev[moving]

    ux = tv[moving, 0] / t_spd[moving]
    uy = tv[moving, 1] / t_spd[moving]
    ex = err[moving, 0]
    ey = err[moving, 1]
    lon = ex * ux + ey * uy
    lat = np.abs(ex * uy - ey * ux)

    out["tracking_frames"] = int(np.count_nonzero(moving))
    out["dev_p50"] = _pct(dev_m, 50)
    out["dev_p90"] = _pct(dev_m, 90)
    out["dev_p95"] = _pct(dev_m, 95)
    out["dev_mean"] = _mean(dev_m)
    out["lon_p10"] = _pct(lon, 10)
    out["lon_p50"] = _pct(lon, 50)
    out["lon_p90"] = _pct(lon, 90)
    out["lat_p50"] = _pct(lat, 50)
    out["lat_p90"] = _pct(lat, 90)

    # 路径长度比 P/T（仅在目标活跃移动段首尾之间；对目标做零相位 5 点三角平滑以剔除检测器单帧抖动虚增）
    idx_mov = np.flatnonzero(moving)
    i0, i1 = int(idx_mov[0]), int(idx_mov[-1])
    if i1 > i0:
        c_seg = c_pts[i0 : i1 + 1]
        t_seg = t_pts[i0 : i1 + 1]
        if t_seg.shape[0] >= 5:
            ker = np.array([1.0, 2.0, 3.0, 2.0, 1.0], dtype=np.float64) / 9.0
            tx_s = np.convolve(np.pad(t_seg[:, 0], 2, mode="edge"), ker, mode="valid")
            ty_s = np.convolve(np.pad(t_seg[:, 1], 2, mode="edge"), ker, mode="valid")
            t_seg = np.column_stack([tx_s, ty_s])
        c_len = float(np.sum(np.hypot(*np.diff(c_seg, axis=0).T)))
        t_len = float(np.sum(np.hypot(*np.diff(t_seg, axis=0).T)))
        if t_len > 20.0:
            out["path_ratio"] = round(c_len / t_len, 3)

    # 急转弯检测（角度变化 >= 45° 且转弯前后速度 >= 50 px/s，NMS 间隔 0.5s）
    win = 4  # ~133ms
    if n > 2 * win + 12:
        angles = np.zeros(n, dtype=np.float64)
        u_pre_arr = np.zeros((n, 2), dtype=np.float64)
        u_post_arr = np.zeros((n, 2), dtype=np.float64)
        for i in range(win, n - win - 1):
            vp = (t_pts[i] - t_pts[i - win]) / (win * dt)
            vq = (t_pts[i + win] - t_pts[i]) / (win * dt)
            sp = float(np.hypot(vp[0], vp[1]))
            sq = float(np.hypot(vq[0], vq[1]))
            if sp < 50.0 or sq < 50.0:
                continue
            up = vp / sp
            uq = vq / sq
            cos_a = max(-1.0, min(1.0, float(up[0] * uq[0] + up[1] * uq[1])))
            ang = math.degrees(math.acos(cos_a))
            if ang >= 45.0:
                angles[i] = ang
                u_pre_arr[i] = up
                u_post_arr[i] = uq

        # 贪心非极大值抑制，最小间隔 15 帧 (0.5s)
        turns: list[int] = []
        cand = np.argsort(-angles)
        for idx in cand:
            i = int(idx)
            if angles[i] < 45.0:
                break
            if any(abs(i - prev) < 15 for prev in turns):
                continue
            turns.append(i)
        turns.sort()

        # 光标 3 帧平滑速度用于反应延迟估计
        cv = np.zeros_like(c_pts)
        cv[1:-1] = (c_pts[2:] - c_pts[:-2]) / (2.0 * dt)
        overshoots: list[float] = []
        reactions: list[float] = []
        for ti in turns:
            up = u_pre_arr[ti]
            uq = u_post_arr[ti]
            j_end = min(n, ti + 12)  # 0~367ms 过冲观测窗
            if j_end <= ti + 2:
                continue
            proj0 = float(np.dot(c_pts[ti] - t_pts[ti], up))
            projs = [float(np.dot(c_pts[j] - t_pts[ti], up)) for j in range(ti + 1, j_end)]
            peak = max(projs) if projs else proj0
            # 相对拐点 t_pts[ti] 沿旧方向多冲出的像素数
            over = max(0.0, peak - max(0.0, proj0))
            overshoots.append(over)

            r_end = min(n - 1, ti + 16)  # 最多观察 500ms
            for j in range(ti + 1, r_end):
                v = cv[j]
                sp = float(np.hypot(v[0], v[1]))
                if sp < 30.0:
                    continue
                vh = v / sp
                d_post = float(np.dot(vh, uq))
                d_pre = float(np.dot(vh, up))
                if d_post > d_pre and d_post >= 0.4:
                    reactions.append((j - ti) * dt * 1000.0)
                    break

        out["turn_count"] = len(turns)
        if overshoots:
            ov = np.asarray(overshoots, dtype=np.float64)
            out["turn_overshoot_p50"] = _pct(ov, 50)
            out["turn_overshoot_p90"] = _pct(ov, 90)
        if reactions:
            rc = np.asarray(reactions, dtype=np.float64)
            out["turn_reaction_ms_p50"] = _pct(rc, 50)

    return out


def _trim_initial_static_window(t: np.ndarray, target_xy: np.ndarray, modes: list[str | None] | None) -> slice:
    """剔除开局倒计时静止段，返回真正开始移动追踪的切片。"""
    n = t.size
    if n == 0:
        return slice(0, 0)
    start = 0
    if modes is not None and len(modes) == n:
        non_cd = [i for i, m in enumerate(modes) if m is not None and m != "COUNTDOWN"]
        if non_cd:
            start = non_cd[0]
            return slice(start, n)
    # 无 mode 标签时：找目标首次离开起点超过 15px 的位置
    p0 = target_xy[0]
    disp = np.hypot(target_xy[:, 0] - p0[0], target_xy[:, 1] - p0[1])
    moved = np.flatnonzero(disp >= 15.0)
    if moved.size > 0:
        start = int(moved[0])
    return slice(start, n)


def summarize_human_round(
    header: dict[str, Any],
    move_rows: list[dict[str, Any]],
    frame_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """汇总单局真人采集记录的全部运动学与追踪误差指标。"""
    duration_s = 0.0
    if frame_rows:
        duration_s = max(0.0, float(frame_rows[-1].get("t", 0.0)) - float(frame_rows[0].get("t", 0.0)))
    elif move_rows:
        duration_s = max(0.0, float(move_rows[-1].get("t", 0.0)) - float(move_rows[0].get("t", 0.0)))

    summary: dict[str, Any] = {
        "kind": "human",
        "source_video": header.get("source_video"),
        "transform": header.get("transform", "none"),
        "matched_bot_trace": header.get("matched_bot_trace"),
        "duration_s": round(duration_s, 2),
        "move_count": len(move_rows),
        "frame_count": len(frame_rows),
        "active_frames": 0,
    }

    # 1) 原始高频鼠标事件流指标（使用逆变换后的 orig_x/orig_y，与 display 步长完全等价）
    active_start = int(header.get("active_start") or 0)
    active_end = int(header.get("active_end") or 10**9)
    active_moves = [
        r for r in move_rows
        if active_start <= int(r.get("frame", active_start)) <= active_end
        and r.get("orig_x") is not None
        and r.get("orig_y") is not None
    ]
    use_moves = active_moves if len(active_moves) >= 10 else [
        r for r in move_rows if r.get("orig_x") is not None and r.get("orig_y") is not None
    ]
    if use_moves:
        mt = np.asarray([float(r["t"]) for r in use_moves], dtype=np.float64)
        mx = np.asarray([float(r["orig_x"]) for r in use_moves], dtype=np.float64)
        my = np.asarray([float(r["orig_y"]) for r in use_moves], dtype=np.float64)
        summary.update(_compute_raw_stream_metrics(mt, mx, my))
        summary.update(_compute_kinematics_and_spectrum(mt, np.column_stack([mx, my]), hz=30.0))
    else:
        summary.update(_compute_raw_stream_metrics(np.empty(0), np.empty(0), np.empty(0)))
        summary.update(_compute_kinematics_and_spectrum(np.empty(0), np.empty((0, 2)), hz=30.0))

    # 2) 帧对齐目标追踪误差指标（当素材包含参考目标坐标时）
    paired = [
        r for r in frame_rows
        if r.get("orig_x") is not None
        and r.get("orig_y") is not None
        and isinstance(r.get("target"), list)
        and len(r["target"]) == 2
    ]
    summary["active_frames"] = len(paired)
    if len(paired) >= 10:
        ft = np.asarray([float(r["t"]) for r in paired], dtype=np.float64)
        cxy = np.asarray([[float(r["orig_x"]), float(r["orig_y"])] for r in paired], dtype=np.float64)
        txy = np.asarray([[float(r["target"][0]), float(r["target"][1])] for r in paired], dtype=np.float64)
        modes = [r.get("mode") for r in paired]
        sl = _trim_initial_static_window(ft, txy, modes)
        # 若运动学频谱尚未从 move 流得到，回退用帧采样
        if summary.get("speed_p50") is None:
            summary.update(_compute_kinematics_and_spectrum(ft[sl], cxy[sl], hz=30.0))
        summary.update(_compute_tracking_metrics(ft[sl], cxy[sl], txy[sl], hz=30.0))
    else:
        summary.update(_compute_tracking_metrics(np.empty(0), np.empty((0, 2)), np.empty((0, 2)), hz=30.0))

    return summary


def summarize_bot_jsonl(path: Path, *, only_clean_follow: bool = True) -> dict[str, Any] | None:
    """解析一局 .runtime/recordings/lie-mouse/*.jsonl 并计算与真人完全同口径的指标。"""
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and "t" in rec and "target" in rec:
                rows.append(rec)
    if len(rows) < 20:
        return None
    if only_clean_follow and not any("spread" in r for r in rows[:20]):
        return None

    t_all = np.asarray([float(r["t"]) for r in rows], dtype=np.float64)
    t_rel = t_all - t_all[0]
    txy_all = np.asarray([[float(r["target"][0]), float(r["target"][1])] for r in rows], dtype=np.float64)
    sl = _trim_initial_static_window(t_rel, txy_all, None)
    active_rows = rows[sl]
    if len(active_rows) < 15:
        return None

    at = np.asarray([float(r["t"]) - t_all[0] for r in active_rows], dtype=np.float64)
    # 实际光标追踪位置：使用客户端坐标 smoothed（与 target 同坐标系）
    cxy = np.asarray(
        [
            [
                float((r.get("smoothed") or r["target"])[0]),
                float((r.get("smoothed") or r["target"])[1]),
            ]
            for r in active_rows
        ],
        dtype=np.float64,
    )
    txy = np.asarray([[float(r["target"][0]), float(r["target"][1])] for r in active_rows], dtype=np.float64)

    # 原始发出的整数屏幕鼠标事件流（仅 moved == True）
    sent = [r for r in active_rows if r.get("moved") and isinstance(r.get("screen"), list) and len(r["screen"]) == 2]
    if len(sent) >= 3:
        st = np.asarray([float(r["t"]) - t_all[0] for r in sent], dtype=np.float64)
        sx = np.asarray([float(r["screen"][0]) for r in sent], dtype=np.float64)
        sy = np.asarray([float(r["screen"][1]) for r in sent], dtype=np.float64)
        raw_metrics = _compute_raw_stream_metrics(st, sx, sy)
        # 频谱与速度也用实际发出的整数鼠标轨迹，与真人 OS 鼠标事件同口径
        kin_metrics = _compute_kinematics_and_spectrum(st, np.column_stack([sx, sy]), hz=30.0)
    else:
        raw_metrics = _compute_raw_stream_metrics(at, cxy[:, 0], cxy[:, 1])
        kin_metrics = _compute_kinematics_and_spectrum(at, cxy, hz=30.0)

    trk_metrics = _compute_tracking_metrics(at, cxy, txy, hz=30.0)
    summary: dict[str, Any] = {
        "kind": "bot",
        "file": path.name,
        "duration_s": round(float(at[-1] - at[0]), 2),
        "move_count": len(sent),
        "frame_count": len(active_rows),
        "active_frames": len(active_rows),
    }
    summary.update(raw_metrics)
    summary.update(kin_metrics)
    summary.update(trk_metrics)
    return summary


_METRIC_SPEC: list[tuple[str, str, str]] = [
    ("raw_hz", "原始鼠标频率", "Hz"),
    ("dt_p50_ms", "鼠标事件间隔 p50", "ms"),
    ("dt_p90_ms", "鼠标事件间隔 p90", "ms"),
    ("step_1px_pct", "单步 <=1px 占比", "%"),
    ("step_2px_pct", "单步 ~2px 占比", "%"),
    ("step_3_5px_pct", "单步 3-5px 占比", "%"),
    ("step_gt5px_pct", "单步 >5px 占比", "%"),
    ("step_p50_px", "单步位移 p50", "px"),
    ("step_p90_px", "单步位移 p90", "px"),
    ("dev_p50", "追踪偏差 dev p50", "px"),
    ("dev_p90", "追踪偏差 dev p90", "px"),
    ("dev_p95", "追踪偏差 dev p95", "px"),
    ("lon_p50", "纵向超前/滞后 lon p50", "px"),
    ("lon_p10", "纵向最大滞后 lon p10", "px"),
    ("lat_p50", "侧向偏移 lat p50", "px"),
    ("lat_p90", "侧向偏移 lat p90", "px"),
    ("turn_overshoot_p50", "急转过冲距离 p50", "px"),
    ("turn_reaction_ms_p50", "急转反应延迟 p50", "ms"),
    ("path_ratio", "路径长度比 P/T", "x"),
    ("rev_pct", "方向反转率 (>90°)", "%"),
    ("micro_flip_pct", "1-2px 微抖折返率", "%"),
    ("speed_p50", "30Hz 移动速度 p50", "px/s"),
    ("speed_p90", "30Hz 移动速度 p90", "px/s"),
    ("accel_p90", "30Hz 加速度 p90", "px/s²"),
    ("spec_low_pct", "频谱 0.5-2Hz (主追踪)", "%"),
    ("spec_mid_pct", "频谱 2-5Hz (修正微调)", "%"),
    ("spec_high_pct", "频谱 >6Hz (高频抖动)", "%"),
]


def aggregate_rounds(rounds: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    agg: dict[str, dict[str, float | None]] = {}
    for key, _label, _unit in _METRIC_SPEC:
        med, sd = _median_and_std([r.get(key) for r in rounds])
        agg[key] = {"median": med, "std": sd}
    return agg


def compare_human_vs_bot(
    human_dir: Path = HUMAN_DIR,
    mouse_dir: Path = MOUSE_DIR,
    *,
    only_clean_follow_bot: bool = True,
) -> dict[str, Any]:
    human_rounds: list[dict[str, Any]] = []
    if human_dir.is_dir():
        for jf in sorted(human_dir.glob("*.jsonl")):
            hdr, moves, frames = load_human_jsonl(jf)
            if hdr.get("kind") == "header":
                s = summarize_human_round(hdr, moves, frames)
                s["file"] = jf.name
                human_rounds.append(s)

    bot_rounds: list[dict[str, Any]] = []
    if mouse_dir.is_dir():
        for jf in sorted(mouse_dir.glob("*.jsonl")):
            s = summarize_bot_jsonl(jf, only_clean_follow=only_clean_follow_bot)
            if s is not None:
                bot_rounds.append(s)

    return {
        "human_count": len(human_rounds),
        "bot_count": len(bot_rounds),
        "human_agg": aggregate_rounds(human_rounds),
        "bot_agg": aggregate_rounds(bot_rounds),
        "human_rounds": human_rounds,
        "bot_rounds": bot_rounds,
    }


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad_display(text: str, width: int) -> str:
    pad = max(0, width - _display_width(text))
    return text + " " * pad


def _fmt_val(med: float | None, sd: float | None, unit: str) -> str:
    if med is None:
        return "—"
    if sd is None or sd == 0.0:
        return f"{med:.2f} {unit}".rstrip()
    return f"{med:.2f} ± {sd:.2f} {unit}".rstrip()


def format_round_brief(summary: dict[str, Any]) -> str:
    """生成给采集器画布结束卡片展示的简洁 2 行摘要。"""
    parts1 = [
        f"鼠标事件 {summary.get('move_count', 0)} 条",
        f"频率 {summary['raw_hz']} Hz" if summary.get("raw_hz") is not None else "频率 —",
        f"反转率 {summary['rev_pct']}%" if summary.get("rev_pct") is not None else "反转率 —",
        f"单步 p50={summary['step_p50_px']}px" if summary.get("step_p50_px") is not None else "",
    ]
    parts2 = []
    if summary.get("dev_p50") is not None:
        parts2.append(f"偏差 dev p50/p90 = {summary['dev_p50']}/{summary['dev_p90']} px")
    if summary.get("lon_p50") is not None:
        sign = "超前" if summary["lon_p50"] > 0 else "滞后"
        parts2.append(f"纵向{sign} {abs(summary['lon_p50']):.1f} px")
    if summary.get("turn_overshoot_p50") is not None:
        parts2.append(f"拐点过冲 {summary['turn_overshoot_p50']} px")
    if summary.get("turn_reaction_ms_p50") is not None:
        parts2.append(f"反应延迟 {summary['turn_reaction_ms_p50']:.0f} ms")
    if not parts2:
        parts2.append("（本素材无 YOLO 目标轨迹，仅统计纯鼠标运动学）")
    return "  ·  ".join(p for p in parts1 if p) + "\n" + "  ·  ".join(parts2)


def _build_insights(h_agg: dict[str, Any], b_agg: dict[str, Any]) -> list[str]:
    tips: list[str] = []

    def g(agg: dict[str, Any], key: str) -> float | None:
        return agg.get(key, {}).get("median")

    h_dev, b_dev = g(h_agg, "dev_p50"), g(b_agg, "dev_p50")
    if h_dev is not None and b_dev is not None:
        if b_dev < h_dev * 0.7:
            tips.append(
                f"• 当前算法追踪偏差 (dev p50={b_dev}px) 明显紧于真人 ({h_dev}px)，后续可放宽跟随阻尼与稳态误差包络。"
            )
        elif b_dev > h_dev * 1.35:
            tips.append(
                f"• 当前算法追踪偏差 (dev p50={b_dev}px) 反而大于真人 ({h_dev}px)，可适度加快主响应增益。"
            )

    h_lon, b_lon = g(h_agg, "lon_p50"), g(b_agg, "lon_p50")
    if h_lon is not None and b_lon is not None:
        tips.append(
            f"• 纵向追踪相位：真人 lon p50 = {h_lon:+.1f}px，算法 = {b_lon:+.1f}px（负值=滞后目标，正值=提前预判）。"
        )

    h_over, b_over = g(h_agg, "turn_overshoot_p50"), g(b_agg, "turn_overshoot_p50")
    h_react, b_react = g(h_agg, "turn_reaction_ms_p50"), g(b_agg, "turn_reaction_ms_p50")
    if h_over is not None and b_over is not None:
        tips.append(
            f"• 急转拐点：真人过冲 {h_over:.1f}px / 反应 {h_react or 0:.0f}ms，算法过冲 {b_over:.1f}px / 反应 {b_react or 0:.0f}ms。"
        )

    h_1px, b_1px = g(h_agg, "step_1px_pct"), g(b_agg, "step_1px_pct")
    if h_1px is not None and b_1px is not None and abs(h_1px - b_1px) >= 15.0:
        tips.append(
            f"• 单步微幅分布差异显著：<=1px 占比 真人 {h_1px:.1f}% vs 算法 {b_1px:.1f}%，可据此校准发包节拍与步长分布。"
        )

    h_hi, b_hi = g(h_agg, "spec_high_pct"), g(b_agg, "spec_high_pct")
    h_mid, b_mid = g(h_agg, "spec_mid_pct"), g(b_agg, "spec_mid_pct")
    if h_hi is not None and b_hi is not None:
        tips.append(
            f"• 速度频谱：2-5Hz 人手修正带 真人 {h_mid or 0:.1f}% vs 算法 {b_mid or 0:.1f}%；"
            f">6Hz 高频抖动带 真人 {h_hi:.1f}% vs 算法 {b_hi:.1f}%。"
        )
    return tips


def format_report(
    human_dir: Path = HUMAN_DIR,
    mouse_dir: Path = MOUSE_DIR,
    *,
    only_clean_follow_bot: bool = True,
) -> str:
    data = compare_human_vs_bot(human_dir, mouse_dir, only_clean_follow_bot=only_clean_follow_bot)
    h_cnt = data["human_count"]
    b_cnt = data["bot_count"]
    h_agg = data["human_agg"]
    b_agg = data["bot_agg"]

    lines = [
        "================ 测谎小游戏：真人手玩 vs 当前算法 轨迹对比报告 ================",
        f"真人采集样本：{h_cnt} 局 ({human_dir})",
        f"算法对照样本：{b_cnt} 局 ({mouse_dir}" + ("，仅 clean_follow" if only_clean_follow_bot else "，全部历史") + ")",
        "",
    ]
    if h_cnt == 0:
        lines.append("尚无真人采集样本！请先在采集器中按空格游玩几局（建议 10~20 局以上）再刷新本报告。")
        lines.append("")

    header_line = (
        f"{_pad_display('指标', 28)} | "
        f"{_pad_display('真人 (中位数 ± 局间std)', 26)} | "
        f"{_pad_display('算法 (中位数 ± 局间std)', 26)}"
    )
    lines.append(header_line)
    lines.append("-" * _display_width(header_line))
    for key, label, unit in _METRIC_SPEC:
        hm, hs = h_agg[key]["median"], h_agg[key]["std"]
        bm, bs = b_agg[key]["median"], b_agg[key]["std"]
        lines.append(
            f"{_pad_display(label, 28)} | "
            f"{_pad_display(_fmt_val(hm, hs, unit), 26)} | "
            f"{_pad_display(_fmt_val(bm, bs, unit), 26)}"
        )

    tips = _build_insights(h_agg, b_agg)
    if tips:
        lines.append("")
        lines.append("---------------- 关键差异与拟人化调参线索 ----------------")
        lines.extend(tips)

    if h_cnt > 0:
        lines.append("")
        lines.append(f"---------------- 最近 {min(10, h_cnt)} 局真人单局明细 ----------------")
        for r in data["human_rounds"][-10:]:
            dev_s = f"dev={r['dev_p50']}/{r['dev_p90']}px" if r.get("dev_p50") is not None else "无目标"
            lon_s = f"lon={r['lon_p50']:+.1f}px" if r.get("lon_p50") is not None else ""
            lines.append(
                f"  {r.get('file', '')} [{r.get('transform')}]  "
                f"moves={r.get('move_count')} ({r.get('raw_hz')}Hz)  "
                f"rev={r.get('rev_pct')}%  {dev_s}  {lon_s}"
            )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="分析真人手玩测谎轨迹并与当前算法轨迹做全维度对比")
    parser.add_argument("--human-dir", type=Path, default=HUMAN_DIR)
    parser.add_argument("--mouse-dir", type=Path, default=MOUSE_DIR)
    parser.add_argument("--all-bot", action="store_true", help="包含全部历史 lie-mouse（默认仅近期 clean_follow）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出全部汇总数据")
    args = parser.parse_args()

    if args.json:
        data = compare_human_vs_bot(args.human_dir, args.mouse_dir, only_clean_follow_bot=not args.all_bot)
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(format_report(args.human_dir, args.mouse_dir, only_clean_follow_bot=not args.all_bot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
