"""测谎小游戏录像去绿准星预处理（时域相位配准借真纹理 + 可选目标轨迹提取）。

为什么要做时域配准借像素，而不是直接单帧 OpenCV inpaint：
- 石盘纹理非常细碎，单帧 inpaint 会在原准星处留下一块跟着图形移动的模糊补丁，肉眼手玩时会下意识
  去追那块模糊斑，导致采集到的人手轨迹失真。
- 石盘背景做刚体平移且绿准星随图形移动：用 PhaseRegistration 把相邻帧石盘对齐，从时间最近且该处
  没有准星的帧里直接借回清晰真实的石盘像素，仅在极少数全程被遮挡像素（例如倒计时纯白图形上静止的
  准星）回退到小半径 TELEA 修补，并做边缘羽化，肉眼回放几乎看不出痕迹。

用法：
    python -m scripts.lie_human.clean_video                  # 处理全部未处理的原始录像（含 YOLO 目标对齐）
    python -m scripts.lie_human.clean_video --no-yolo        # 不加载 YOLO，仅快速去准星（几秒一局）
    python -m scripts.lie_human.clean_video --preview        # 额外输出前后对比预览图到 lie-clean/previews/
    python -m scripts.lie_human.clean_video --limit 2        # 只先处理最新 2 局检验效果
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RAW_DIR = ROOT / ".runtime" / "recordings" / "lie-detector"
CLEAN_DIR = ROOT / ".runtime" / "recordings" / "lie-clean"
MOUSE_DIR = ROOT / ".runtime" / "recordings" / "lie-mouse"
CURSOR_DIR = ROOT / "data" / "templates" / "cursor"

# 1366x768 客户区里石盘的标准经验区域（仅在自动定位失败时作兜底）
DEFAULT_ARENA_ROI = (304, 117, 758, 496)


def find_matching_mouse_trace(video_path: Path, mouse_dir: Path = MOUSE_DIR) -> str | None:
    """按文件名时间戳匹配对应的原始 lie-mouse/*.jsonl（允许 ±60 秒，因为轨迹在结束时落盘）。"""
    if not mouse_dir.is_dir():
        return None
    try:
        v_ts = datetime.strptime(video_path.stem[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return None
    best_name, best_dt = None, 60.0
    for jf in mouse_dir.glob("*.jsonl"):
        try:
            m_ts = datetime.strptime(jf.stem[:15], "%Y%m%d-%H%M%S").timestamp()
        except ValueError:
            continue
        dt = abs(m_ts - v_ts)
        if dt < best_dt:
            best_dt, best_name = dt, jf.name
    return best_name


def _detect_stone_roi_fast(frame: np.ndarray) -> tuple[int, int, int, int] | None:
    """无 YOLO 时的快速石盘 ROI 定位：找画面中部最大土黄色石盘矩形。"""
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    # 冒险岛测谎石盘呈暖棕/土黄色：H 10~32, S 45~220, V 60~240
    stone = cv2.inRange(hsv, (10, 45, 60), (32, 220, 240))
    # 屏蔽边缘和顶部/底部 HUD
    stone[: int(h * 0.08), :] = 0
    stone[int(h * 0.88):, :] = 0
    stone[:, : int(w * 0.12)] = 0
    stone[:, int(w * 0.88):] = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    closed = cv2.morphologyEx(stone, cv2.MORPH_CLOSE, kernel)
    closed = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)
    num, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    best = None
    for i in range(1, num):
        x, y, rw, rh, area = (int(stats[i, k]) for k in range(5))
        if rw < w * 0.35 or rh < h * 0.35:
            continue
        fill = area / max(1, rw * rh)
        if fill < 0.72:
            continue
        if best is None or area > best[0]:
            best = (area, (x, y, rw, rh))
    return None if best is None else best[1]


def _load_crosshair_template():
    img_p = CURSOR_DIR / "crosshair.png"
    msk_p = CURSOR_DIR / "crosshair_mask.png"
    meta_p = CURSOR_DIR / "meta.json"
    if not (img_p.exists() and msk_p.exists() and meta_p.exists()):
        return None
    img = cv2.imread(str(img_p), cv2.IMREAD_COLOR)
    msk = cv2.imread(str(msk_p), cv2.IMREAD_GRAYSCALE)
    if img is None or msk is None:
        return None
    return img, msk


def detect_crosshair_mask(arena_bgr: np.ndarray, template=None) -> tuple[np.ndarray, tuple[float, float] | None]:
    """在石盘区域内检测绿色瞄准准星掩膜（含外圈黑边与 JPEG 压缩晕染）。

    返回 (mask_u8, center_xy_or_None)，其中 mask_u8 像素值为 0 或 255。
    """
    h, w = arena_bgr.shape[:2]
    hsv = cv2.cvtColor(arena_bgr, cv2.COLOR_BGR2HSV)
    # 亮绿色主体（与 yolo_tracker.py 一致，略放宽下限以覆盖抗锯齿绿边）
    raw_green = cv2.inRange(hsv, (30, 70, 95), (88, 255, 255))
    # 小闭运算把十字分隔开的四块绿色连成单个连通域
    merged = cv2.morphologyEx(raw_green, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    num, labels, stats, centroids = cv2.connectedComponentsWithStats(merged, connectivity=8)

    mask = np.zeros((h, w), np.uint8)
    best_blob = None
    for i in range(1, num):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if not (45 <= area <= 3600 and 10 <= bw <= 68 and 10 <= bh <= 68):
            continue
        aspect = max(bw, bh) / max(1, min(bw, bh))
        if aspect > 2.2:
            continue
        if best_blob is None or area > best_blob[0]:
            best_blob = (area, i, (float(centroids[i, 0]), float(centroids[i, 1])))

    center = None
    if best_blob is not None:
        _, idx, center = best_blob
        mask[labels == idx] = 255

    # 模板匹配双重兜底（覆盖极亮白背景下饱和度偏低导致 HSV 漏检边缘的情况）
    if template is not None:
        tpl_img, tpl_msk = template
        th, tw = tpl_img.shape[:2]
        if h >= th and w >= tw:
            m3 = cv2.merge([tpl_msk, tpl_msk, tpl_msk])
            pixels = max(1, int((tpl_msk > 0).sum()) * 3)
            if center is not None:
                cx, cy = int(round(center[0])), int(round(center[1]))
                x0, y0 = max(0, cx - tw), max(0, cy - th)
                x1, y1 = min(w, cx + tw), min(h, cy + th)
            else:
                x0, y0, x1, y1 = 0, 0, w, h
            if x1 - x0 >= tw and y1 - y0 >= th:
                sub = np.ascontiguousarray(arena_bgr[y0:y1, x0:x1])
                res = cv2.matchTemplate(sub, tpl_img, cv2.TM_SQDIFF, mask=m3)
                low, _, loc, _ = cv2.minMaxLoc(res)
                rms = math.sqrt(max(0.0, low) / pixels)
                if rms <= 32.0:
                    lx, ly = x0 + loc[0], y0 + loc[1]
                    mask[ly:ly + th, lx:lx + tw] = np.maximum(mask[ly:ly + th, lx:lx + tw], tpl_msk)
                    center = (lx + tw * 0.5, ly + th * 0.5)

    if mask.any():
        # 膨胀 5px（11x11 椭圆核）完整覆盖准星 1~2px 黑色描边及外侧压缩边
        dilate_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        mask = cv2.dilate(mask, dilate_k)
    return mask, center


def _is_stone_arena_frame(arena_bgr: np.ndarray) -> bool:
    """判断该帧 ROI 内是否已展开石盘（避免在小游戏开启前/关闭后误删地图背景的绿叶藤蔓）。"""
    h, w = arena_bgr.shape[:2]
    small = cv2.resize(arena_bgr, (max(1, w // 4), max(1, h // 4)), interpolation=cv2.INTER_NEAREST)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    stone = (hsv[:, :, 0] >= 10) & (hsv[:, :, 0] <= 34) & (hsv[:, :, 1] >= 40) & (hsv[:, :, 2] >= 55)
    white = (hsv[:, :, 1] < 45) & (hsv[:, :, 2] > 195)
    # 石盘正常呈暖黄土色（约 70%+ 像素），闪白帧为高白（75%+ 像素）
    return float(np.mean(stone)) > 0.38 or float(np.mean(white)) > 0.65


def _is_flash_arena(arena_bgr: np.ndarray) -> bool:
    h, w = arena_bgr.shape[:2]
    small = cv2.resize(arena_bgr, (max(1, w // 4), max(1, h // 4)), interpolation=cv2.INTER_NEAREST)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    return float(np.mean((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 215))) > 0.72


def _compute_temporal_shifts(arenas: list[np.ndarray], masks: list[np.ndarray]) -> tuple[list[int], list[tuple[float, float]]]:
    """用 PhaseRegistration 计算相邻石盘帧的刚体背景平移并累积成连续段坐标。

    返回 (seg_ids, cum_pos)：同一连续段内，把帧 j 移到帧 t 所需的平移量是
    dx = cum_pos[t][0] - cum_pos[j][0], dy = cum_pos[t][1] - cum_pos[j][1]。
    """
    from src.anticheat.tracker.phase_registration import PhaseRegistration

    n = len(arenas)
    if n == 0:
        return [], []
    h, w = arenas[0].shape[:2]
    window = cv2.createHanningWindow((w, h), cv2.CV_32F)
    reg = PhaseRegistration(window)
    seg_ids = [0] * n
    cum_pos: list[tuple[float, float]] = [(0.0, 0.0)] * n
    seg = 0
    prev_gray = None

    for i in range(n):
        if _is_flash_arena(arenas[i]):
            seg += 1
            seg_ids[i] = seg
            cum_pos[i] = (0.0, 0.0)
            prev_gray = None
            reg.clear()
            seg += 1
            continue
        gray_u8 = cv2.cvtColor(arenas[i], cv2.COLOR_BGR2GRAY)
        if masks[i].any():
            # 配准前先粗略填掉绿准星，避免准星运动干扰相位相关峰值
            gray_u8 = cv2.inpaint(gray_u8, masks[i], 3, cv2.INPAINT_TELEA)
        gray = gray_u8.astype(np.float32)
        if prev_gray is None:
            seg_ids[i] = seg
            cum_pos[i] = (0.0, 0.0)
            prev_gray = gray
            continue
        (sx, sy), resp = reg.correlate(prev_gray, gray)
        if resp < 0.28 or abs(sx) > w * 0.15 or abs(sy) > h * 0.15:
            seg += 1
            seg_ids[i] = seg
            cum_pos[i] = (0.0, 0.0)
            reg.clear()
        else:
            seg_ids[i] = seg
            cum_pos[i] = (cum_pos[i - 1][0] + float(sx), cum_pos[i - 1][1] + float(sy))
        prev_gray = gray
    return seg_ids, cum_pos


def _patch_arena_frame(
    idx: int,
    arenas: list[np.ndarray],
    masks: list[np.ndarray],
    seg_ids: list[int],
    cum_pos: list[tuple[float, float]],
    max_search: int = 45,
) -> tuple[np.ndarray, float]:
    """对第 idx 帧石盘做时域配准借像素去准星。返回 (clean_arena, temporal_fill_ratio)。"""
    mask = masks[idx]
    if not mask.any():
        return arenas[idx], 1.0

    cur = arenas[idx]
    h, w = cur.shape[:2]
    ys, xs = np.nonzero(mask)
    # 仅在掩膜外接矩形 + 边距上做局部 warp，速度极快且亚像素精准
    pad = 8
    rx0 = max(0, int(xs.min()) - pad)
    ry0 = max(0, int(ys.min()) - pad)
    rx1 = min(w, int(xs.max()) + pad + 1)
    ry1 = min(h, int(ys.max()) + pad + 1)
    bw, bh = rx1 - rx0, ry1 - ry0

    filled = cur[ry0:ry1, rx0:rx1].copy()
    local_mask = mask[ry0:ry1, rx0:rx1] > 0
    total_px = int(local_mask.sum())
    rem = local_mask.copy()

    seg = seg_ids[idx]
    cx, cy = cum_pos[idx]
    n = len(arenas)

    # 局部网格坐标（在当前帧石盘坐标系里）
    grid_x, grid_y = np.meshgrid(
        np.arange(rx0, rx1, dtype=np.float32),
        np.arange(ry0, ry1, dtype=np.float32),
    )

    for step in range(1, max_search + 1):
        if not rem.any():
            break
        for sign in (1, -1):
            j = idx + sign * step
            if j < 0 or j >= n or seg_ids[j] != seg:
                continue
            # 帧 j -> 帧 idx 的平移量为 (dx, dy)，所以帧 idx 的 (x, y) 对应帧 j 的 (x - dx, y - dy)
            dx = cx - cum_pos[j][0]
            dy = cy - cum_pos[j][1]
            map_x = grid_x - np.float32(dx)
            map_y = grid_y - np.float32(dy)
            valid = (map_x >= 1.0) & (map_x <= w - 2.0) & (map_y >= 1.0) & (map_y <= h - 2.0)
            if not (rem & valid).any():
                continue
            # 检查邻帧对应位置是否未被准星遮挡
            nb_mask = cv2.remap(
                masks[j], map_x, map_y,
                interpolation=cv2.INTER_NEAREST,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=255,
            )
            usable = rem & valid & (nb_mask == 0)
            if not usable.any():
                continue
            nb_bgr = cv2.remap(
                arenas[j], map_x, map_y,
                interpolation=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
            filled[usable] = nb_bgr[usable]
            rem[usable] = False
            if not rem.any():
                break

    temporal_ratio = 1.0 - (int(rem.sum()) / max(1, total_px))
    if rem.any():
        # 仅对极少数全程被遮挡像素（通常是倒计时静止在纯白图形上的中心）做小半径修补
        rem_u8 = (rem.astype(np.uint8) * 255)
        filled = cv2.inpaint(filled, rem_u8, 4, cv2.INPAINT_TELEA)

    # 边缘轻度羽化融合，消除硬接缝
    alpha = cv2.GaussianBlur(local_mask.astype(np.float32), (5, 5), 1.2)[..., None]
    orig_crop = cur[ry0:ry1, rx0:rx1].astype(np.float32)
    blended = np.clip(filled.astype(np.float32) * alpha + orig_crop * (1.0 - alpha), 0, 255).astype(np.uint8)

    out = cur.copy()
    out[ry0:ry1, rx0:rx1] = blended
    return out, temporal_ratio


def _analyze_with_yolo(frames: list[np.ndarray], fps: float):
    """用项目现有的 LieDetectorStateMachine 提取精确 arena_roi、ACTIVE 区间与逐帧 target。"""
    from src.anticheat.tracker.state_machine import DetectorState, LieDetectorStateMachine

    sm = LieDetectorStateMachine(enable_dialog_sentinel=True)
    sm.tracker.warm_up()
    arena_roi = None
    active_start = None
    active_end = None
    targets: list[list[float] | None] = []
    modes: list[str | None] = []
    spreads: list[float | None] = []
    confs: list[float | None] = []

    for i, frame in enumerate(frames):
        res = sm.update(frame, timestamp=i / fps)
        tr = res.track_result
        if res.state == DetectorState.ACTIVE and tr is not None and tr.initialized:
            if arena_roi is None and tr.dialog_roi is not None:
                arena_roi = [int(v) for v in tr.dialog_roi]
            if active_start is None:
                active_start = i
            active_end = i
            targets.append([round(float(tr.x), 1), round(float(tr.y), 1)])
            modes.append(getattr(sm.tracker, "mode", None))
            unc = sm.tracker.uncertainty() if hasattr(sm.tracker, "uncertainty") else None
            spreads.append(None if unc is None else round(float(unc[0]), 1))
            confs.append(None if unc is None else round(float(unc[1]), 3))
        else:
            targets.append(None)
            modes.append(None)
            spreads.append(None)
            confs.append(None)
    return arena_roi, active_start, active_end, targets, modes, spreads, confs


def _save_preview_sheet(orig_arenas, clean_arenas, centers, active_start, active_end, out_path: Path):
    """输出 6 帧去准星前后 2x 局部放大对比图，便于肉眼验收是否无痕。"""
    cand = [i for i, c in enumerate(centers) if c is not None and active_start <= i <= active_end]
    if not cand:
        return
    picks = np.linspace(0, len(cand) - 1, min(6, len(cand)), dtype=int)
    tiles = []
    half = 70
    for pi in picks:
        fi = cand[int(pi)]
        cx, cy = (int(round(v)) for v in centers[fi])
        h, w = orig_arenas[fi].shape[:2]
        x0, x1 = max(0, min(w - 2 * half, cx - half)), min(w, max(2 * half, cx + half))
        y0, y1 = max(0, min(h - 2 * half, cy - half)), min(h, max(2 * half, cy + half))
        a = cv2.resize(orig_arenas[fi][y0:y1, x0:x1], (240, 240), interpolation=cv2.INTER_NEAREST)
        b = cv2.resize(clean_arenas[fi][y0:y1, x0:x1], (240, 240), interpolation=cv2.INTER_NEAREST)
        cv2.putText(a, f"f{fi} orig", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        cv2.putText(b, f"f{fi} clean", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
        tiles.append(np.hstack([a, b]))
    sheet = np.vstack(tiles)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), sheet)


def process_video(
    video_path: Path,
    out_dir: Path = CLEAN_DIR,
    *,
    with_yolo: bool = True,
    preview: bool = False,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """对单局原始测谎录像去除绿色瞄准框并输出干净视频与配套元数据 JSON。"""
    t0 = time.perf_counter()
    say = progress or print
    say(f"正在读取：{video_path.name}")

    meta_in_path = video_path.with_suffix(".json")
    meta_in = json.loads(meta_in_path.read_text(encoding="utf-8")) if meta_in_path.exists() else {}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise OSError(f"无法打开录像：{video_path}")
    fps = float(meta_in.get("fps") or cap.get(cv2.CAP_PROP_FPS) or 30.0)
    frames: list[np.ndarray] = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    if not frames:
        raise ValueError(f"录像为空：{video_path}")
    fh, fw = frames[0].shape[:2]

    arena_roi = None
    active_start, active_end = None, None
    targets = [None] * len(frames)
    modes = [None] * len(frames)
    spreads = [None] * len(frames)
    confs = [None] * len(frames)

    if with_yolo:
        say("  [1/3] 运行 YoloMotionTracker 定位石盘与参考目标轨迹...")
        arena_roi, active_start, active_end, targets, modes, spreads, confs = _analyze_with_yolo(frames, fps)
    if arena_roi is None:
        say("  [1/3] 使用快速石盘检测定位 ROI...")
        for i in range(len(frames) // 4, len(frames) * 3 // 4, 5):
            arena_roi = _detect_stone_roi_fast(frames[i])
            if arena_roi is not None:
                break
        if arena_roi is None:
            arena_roi = list(DEFAULT_ARENA_ROI)

    x0, y0, rw, rh = [int(v) for v in arena_roi]
    x0, y0 = max(0, x0), max(0, y0)
    rw, rh = min(fw - x0, rw), min(fh - y0, rh)
    arena_roi = [x0, y0, rw, rh]

    # 检测石盘内逐帧绿色准星掩膜（仅在石盘已展开的帧上执行，绝不误伤开关前后的地图背景绿叶）
    say("  [2/3] 识别绿色准星并执行时域相位配准无痕修补...")
    template = _load_crosshair_template()
    arenas = [f[y0:y0 + rh, x0:x0 + rw] for f in frames]
    stone_open = [
        (active_start is not None and active_end is not None and active_start - 3 <= i <= active_end + 3)
        or _is_stone_arena_frame(a)
        for i, a in enumerate(arenas)
    ]
    masks: list[np.ndarray] = []
    centers: list[tuple[float, float] | None] = []
    crosshair_frames = 0
    zero_mask = np.zeros((rh, rw), np.uint8)
    for i, a in enumerate(arenas):
        if not stone_open[i]:
            masks.append(zero_mask)
            centers.append(None)
            continue
        m, c = detect_crosshair_mask(a, template)
        masks.append(m)
        centers.append(c)
        if m.any():
            crosshair_frames += 1

    # 若未跑 YOLO，按石盘展开与准星区间估算小游戏区间
    if active_start is None:
        hits = [i for i, c in enumerate(centers) if c is not None]
        if not hits:
            hits = [i for i, opened in enumerate(stone_open) if opened]
        if hits:
            active_start, active_end = hits[0], hits[-1]
        else:
            active_start, active_end = min(90, len(frames) - 1), len(frames) - 1

    seg_ids, cum_pos = _compute_temporal_shifts(arenas, masks)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_video = out_dir / f"{video_path.stem}.avi"
    out_json = out_dir / f"{video_path.stem}.json"
    writer = cv2.VideoWriter(str(out_video), cv2.VideoWriter_fourcc(*"MJPG"), fps, (fw, fh))
    if not writer.isOpened():
        raise OSError(f"无法创建输出视频：{out_video}")

    clean_arenas = []
    fill_ratios = []
    try:
        for i in range(len(frames)):
            if masks[i].any():
                ca, ratio = _patch_arena_frame(i, arenas, masks, seg_ids, cum_pos)
                fill_ratios.append(ratio)
                clean_arenas.append(ca)
                out_frame = frames[i].copy()
                out_frame[y0:y0 + rh, x0:x0 + rw] = ca
                writer.write(out_frame)
            else:
                clean_arenas.append(arenas[i])
                writer.write(frames[i])
    finally:
        writer.release()

    if preview:
        _save_preview_sheet(
            arenas, clean_arenas, centers, active_start, active_end,
            out_dir / "previews" / f"{video_path.stem}_preview.jpg",
        )

    avg_temporal = round(100.0 * float(np.mean(fill_ratios)), 1) if fill_ratios else 100.0
    metadata = {
        "schema_version": 1,
        "source_video": video_path.name,
        "matched_mouse_trace": find_matching_mouse_trace(video_path),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "width": fw,
        "height": fh,
        "fps": fps,
        "frames": len(frames),
        "duration_s": round(len(frames) / fps, 3),
        "arena_roi": arena_roi,
        "active_start": int(active_start),
        "active_end": int(active_end),
        "crosshair_frames_erased": crosshair_frames,
        "temporal_fill_pct": avg_temporal,
        "has_targets": any(t is not None for t in targets),
        "targets": targets,
        "modes": modes,
        "spreads": spreads,
        "confs": confs,
    }
    out_json.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    say(
        f"  [3/3] 完成：{out_video.name} | 消除 {crosshair_frames}/{len(frames)} 帧绿准星"
        f"（时域真纹理填补率 {avg_temporal}%）| 耗时 {time.perf_counter() - t0:.1f}s"
    )
    return out_video


def process_all(
    raw_dir: Path = RAW_DIR,
    out_dir: Path = CLEAN_DIR,
    *,
    with_yolo: bool = True,
    force: bool = False,
    preview: bool = False,
    limit: int = 0,
    progress: Callable[[str], None] | None = None,
) -> list[Path]:
    say = progress or print
    videos = sorted(raw_dir.glob("*.avi"))
    if limit > 0:
        videos = videos[-limit:]
    if not videos:
        say(f"未在 {raw_dir} 找到原始录像 (.avi)")
        return []
    outputs: list[Path] = []
    for idx, vp in enumerate(videos, 1):
        target_avi = out_dir / f"{vp.stem}.avi"
        target_json = out_dir / f"{vp.stem}.json"
        if not force and target_avi.exists() and target_json.exists():
            say(f"[{idx}/{len(videos)}] 已存在，跳过：{vp.name}")
            outputs.append(target_avi)
            continue
        say(f"[{idx}/{len(videos)}] 处理中：{vp.name}")
        outputs.append(process_video(vp, out_dir, with_yolo=with_yolo, preview=preview, progress=say))
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description="批量消除测谎录像中的绿色瞄准框，生成干净手玩素材")
    parser.add_argument("videos", nargs="*", help="指定要处理的 .avi 路径（留空则处理全部原始录像）")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--out-dir", type=Path, default=CLEAN_DIR)
    parser.add_argument("--no-yolo", action="store_true", help="不跑 YOLO 提取目标坐标，仅快速去准星")
    parser.add_argument("--force", action="store_true", help="覆盖已生成的去准星录像")
    parser.add_argument("--preview", action="store_true", help="导出前后 2x 放大对比图用于肉眼验收")
    parser.add_argument("--limit", type=int, default=0, help="仅处理最新 N 局（默认 0=全部）")
    args = parser.parse_args()

    if args.videos:
        for vp in args.videos:
            process_video(Path(vp), args.out_dir, with_yolo=not args.no_yolo, preview=args.preview)
    else:
        process_all(
            args.raw_dir, args.out_dir,
            with_yolo=not args.no_yolo, force=args.force, preview=args.preview, limit=args.limit,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
