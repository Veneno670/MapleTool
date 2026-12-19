"""双机采集层：游戏在 PC2，画面经采集卡（DirectShow/UVC）进 PC1，自动定位并精修 1366×768 客户区。"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

EDGE_DIFF = 18
SIDE_OFFSET = 3
Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    client: Rect
    frame: Rect
    window: Rect
    dpi: int
    minimized: bool
    foreground: bool

    @property
    def client_size(self) -> tuple[int, int]:
        return (self.client[2], self.client[3])


def crop_offset(frame_size: tuple[int, int], info: WindowInfo) -> tuple[int, int] | None:
    fw, fh = frame_size
    cx, cy, cw, ch = info.client
    for rx, ry, rw, rh in (info.frame, info.window):
        if (rw, rh) == (fw, fh):
            ox, oy = cx - rx, cy - ry
            if 0 <= ox and 0 <= oy and ox + cw <= fw and oy + ch <= fh:
                return (ox, oy)
    return None


class CardBackend:
    """OpenCV CAP_DSHOW 读采集卡；后台读帧线程测量真实硬件帧率并原子替换最新帧。"""

    name = "card"

    def __init__(self, device: int | str = 0, size=(1920, 1080), fps: int = 60, fourcc: str = ""):
        self.device, self.size, self.fps_req, self.fourcc = device, tuple(size), int(fps), str(fourcc or "")
        self._lock = threading.Lock()
        self._raw: np.ndarray | None = None
        self._ts = 0.0
        self._id = 0
        self.fps = 0.0
        self.closed = False
        self.error = ""
        self._stop = threading.Event()
        self._cap = None
        self._open()
        self._thread = threading.Thread(target=self._run, name="CaptureCard", daemon=True)
        self._thread.start()

    def _open(self) -> None:
        import cv2
        cap = cv2.VideoCapture(self.device, cv2.CAP_DSHOW) if isinstance(self.device, int) \
            else cv2.VideoCapture(f"video={self.device}", cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            raise RuntimeError(f"打不开采集卡 {self.device!r}（需要管理员权限，且不能被 OBS 等程序占用）")
        if self.fourcc:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*self.fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.size[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.size[1])
        cap.set(cv2.CAP_PROP_FPS, self.fps_req)
        got = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        if got != self.size:
            cap.release()
            raise RuntimeError(f"采集卡协商到 {got[0]}x{got[1]}，不是 {self.size[0]}x{self.size[1]}"
                               "（检查 PC2 输出分辨率与采集卡格式）")
        self._cap = cap
        log.info("采集卡已打开：设备 %r %dx%d@%d", self.device, got[0], got[1], self.fps_req)

    def _run(self) -> None:
        cap = self._cap
        failures = 0
        fps_count = 0
        fps_t0 = time.perf_counter()
        try:
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    failures += 1
                    if failures >= 60:
                        self.error = "采集卡连续读帧失败（线缆/信号/设备被占用）"
                        log.error(self.error)
                        self.closed = True
                        break
                    time.sleep(0.01)
                    continue
                failures = 0
                now = time.perf_counter()
                if frame.ndim == 2 or frame.shape[2] != 3:
                    frame = frame[:, :, :3] if frame.ndim == 3 else np.dstack([frame] * 3)
                fps_count += 1
                if now - fps_t0 >= 1.0:
                    self.fps = fps_count / (now - fps_t0)
                    fps_count, fps_t0 = 0, now
                frame.setflags(write=False)
                with self._lock:
                    self._raw, self._ts = frame, now
                    self._id += 1
        except Exception as exc:
            self.error = f"采集卡读帧异常：{exc}"
            log.exception("采集卡读帧异常")
        finally:
            self.closed = True
            try:
                cap.release()
            except Exception:
                pass

    def latest(self) -> tuple[np.ndarray, float, int] | None:
        with self._lock:
            if self._raw is None:
                return None
            return self._raw, self._ts, self._id

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=2)


def _gray(frame: np.ndarray) -> np.ndarray:
    return frame.astype(np.int16).sum(axis=2) // 3 if frame.ndim == 3 else frame.astype(np.int16)


def _line_fraction(edge: np.ndarray, length: int, axis: int) -> np.ndarray:
    c = np.cumsum(edge, axis=axis, dtype=np.int32)
    pad = [(0, 0), (0, 0)]
    pad[axis] = (1, 0)
    c = np.pad(c, pad)
    if axis == 0:
        return (c[length:, :] - c[:-length, :]) / float(length)
    return (c[:, length:] - c[:, :-length]) / float(length)


def _line_scores(gray: np.ndarray, size: tuple[int, int]):
    w, h = size
    gx = np.abs(np.diff(gray, axis=1)) > EDGE_DIFF
    gy = np.abs(np.diff(gray, axis=0)) > EDGE_DIFF
    vf = _line_fraction(gx, h, 0)
    hf = _line_fraction(gy, w, 1)
    o = SIDE_OFFSET
    vs = np.full_like(vf, -1.0)
    vs[:, o:-o] = vf[:, o:-o] - np.maximum(vf[:, :-2 * o], vf[:, 2 * o:])
    hs = np.full_like(hf, -1.0)
    hs[o:-o, :] = hf[o:-o, :] - np.maximum(hf[:-2 * o, :], hf[2 * o:, :])
    return vs, hs


def locate_client(frame: np.ndarray, size=(1366, 768)) -> tuple[int, int, float] | None:
    H, W = frame.shape[:2]
    w, h = size
    if W < w or H < h:
        return None
    vs, hs = _line_scores(_gray(frame), size)
    ny, nx = H - h + 1, W - w + 1
    ys, xs = np.arange(ny)[:, None], np.arange(nx)[None, :]
    count = np.zeros((ny, nx))
    weakest = np.full((ny, nx), np.inf)
    left_ok = (xs >= 1) & np.ones_like(ys, bool)
    right_ok = (xs + w <= W - 1) & np.ones_like(ys, bool)
    top_ok = (ys >= 1) & np.ones_like(xs, bool)
    bot_ok = (ys + h <= H - 1) & np.ones_like(xs, bool)
    # Windows 游戏窗口客户区左、右、下外侧常带 1px 细边框，强跳变可能落在外扩 1px 处；
    # 顶边紧贴标题栏不外扩，保证四边组合仍唯一锁定客户区原点。
    xl0 = np.clip(xs - 1, 0, W - 2)
    xl1 = np.clip(xs - 2, 0, W - 2)
    v_left = np.where(xs >= 2, np.maximum(vs[ys, xl0], vs[ys, xl1]), vs[ys, xl0])
    xr0 = np.clip(xs + w - 1, 0, W - 2)
    xr1 = np.clip(xs + w, 0, W - 2)
    v_right = np.where(xs + w <= W - 2, np.maximum(vs[ys, xr0], vs[ys, xr1]), vs[ys, xr0])
    yt0 = np.clip(ys - 1, 0, H - 2)
    v_top = hs[yt0, xs]
    yb0 = np.clip(ys + h - 1, 0, H - 2)
    yb1 = np.clip(ys + h, 0, H - 2)
    v_bot = np.where(ys + h <= H - 2, np.maximum(hs[yb0, xs], hs[yb1, xs]), hs[yb0, xs])
    for ok, val in ((left_ok, v_left), (right_ok, v_right),
                    (top_ok, v_top), (bot_ok, v_bot)):
        count += ok
        weakest = np.where(ok, np.minimum(weakest, val), weakest)
    score = np.where(count >= 3, weakest, -1.)
    y, x = np.unravel_index(int(np.argmax(score)), score.shape)
    best = float(score[y, x])
    return (int(x), int(y), best) if best > 0 else None


def client_score(frame: np.ndarray, origin: tuple[int, int], size=(1366, 768)) -> float:
    x, y = origin
    w, h = size
    H, W = frame.shape[:2]
    if x < 0 or y < 0 or x + w > W or y + h > H:
        return -1.
    o = SIDE_OFFSET
    col = lambda k: _gray(frame[y:y + h, k:k + 1])[:, 0]  # noqa: E731
    row = lambda k: _gray(frame[k:k + 1, x:x + w])[0]     # noqa: E731

    def frac(get, k):
        return float((np.abs(get(k) - get(k + 1)) > EDGE_DIFF).mean())

    def side(get, k, limit):
        if k - o < 0 or k + 1 + o >= limit:
            return None
        return frac(get, k) - max(frac(get, k - o), frac(get, k + o))

    def best_side(get, ks, limit):
        cands = [v for k in ks if (v := side(get, k, limit)) is not None]
        return max(cands) if cands else None

    left_ks = [x - 1] + ([x - 2] if x >= 2 else [])
    right_ks = [x + w - 1] + ([x + w] if x + w <= W - 2 else [])
    bot_ks = [y + h - 1] + ([y + h] if y + h <= H - 2 else [])
    vals = [v for v in (best_side(col, left_ks, W) if x >= 1 else None,
                        best_side(col, right_ks, W) if x + w <= W - 1 else None,
                        side(row, y - 1, H) if y >= 1 else None,
                        best_side(row, bot_ks, H) if y + h <= H - 1 else None) if v is not None]
    return float(min(vals)) if len(vals) >= 3 else -1.


STATUS_BAR_DIR = Path(__file__).resolve().parents[2] / "data/templates/capture"
STATUS_BAR_TOP = 700
STATUS_BAR_SEARCH_SCALE = 4


def load_status_bar(directory: Path = STATUS_BAR_DIR):
    import cv2
    image = cv2.imread(str(directory / "status_bar.png"))
    mask = cv2.imread(str(directory / "status_bar_mask.png"), cv2.IMREAD_GRAYSCALE)
    if image is None or mask is None:
        return None
    ys, xs = np.nonzero(mask > 127)
    return ys + STATUS_BAR_TOP, xs, image[ys, xs].astype(np.int16)


def load_status_bar_coarse(directory: Path = STATUS_BAR_DIR, scale: int = STATUS_BAR_SEARCH_SCALE):
    import cv2
    image = cv2.imread(str(directory / "status_bar.png"))
    mask = cv2.imread(str(directory / "status_bar_mask.png"), cv2.IMREAD_GRAYSCALE)
    if image is None or mask is None:
        return None
    bh, bw = image.shape[:2]
    sw, sh = bw // scale, bh // scale
    if sw < 4 or sh < 4:
        return None
    s_tpl = cv2.resize(image, (sw, sh), interpolation=cv2.INTER_AREA)
    s_msk_f = cv2.resize((mask > 127).astype(np.uint8) * 255, (sw, sh), interpolation=cv2.INTER_AREA)
    s_msk = (s_msk_f >= 200).astype(np.uint8)
    if int(s_msk.sum()) < 32:
        return None
    return s_tpl, s_msk, bh, scale


def status_bar_score(frame: np.ndarray, origin: tuple[int, int], ref, tol: int = 8) -> float:
    ys, xs, values = ref
    H, W = frame.shape[:2]
    x, y = origin
    if x < 0 or y < 0 or x + int(xs.max()) >= W or y + int(ys.max()) >= H:
        return -1.0
    got = frame[ys + y, xs + x].astype(np.int16)
    return float((np.abs(got - values).max(1) <= tol).mean())


def refine_origin(frame: np.ndarray, origin: tuple[int, int], ref, search: int = 3, tol: int = 8):
    ys, xs, values = ref
    H, W = frame.shape[:2]
    max_x, max_y = int(xs.max()), int(ys.max())
    scores = []
    for dy in range(-search, search + 1):
        for dx in range(-search, search + 1):
            x, y = origin[0] + dx, origin[1] + dy
            if x < 0 or y < 0 or x + max_x >= W or y + max_y >= H:
                continue
            got = frame[ys + y, xs + x].astype(np.int16)
            scores.append((float((np.abs(got - values).max(1) <= tol).mean()), x, y))
    if len(scores) < 2:
        return None
    scores.sort(reverse=True)
    (best, x, y), second = scores[0], scores[1][0]
    return x, y, best, best - second


def locate_by_status_bar(frame: np.ndarray, ref, coarse, size=(1366, 768), tol: int = 8):
    """在整屏画面中直接搜索游戏底部状态栏并精修客户区左上角坐标。"""
    import cv2
    H, W = frame.shape[:2]
    w, h = size
    s_tpl, s_msk, bh, scale = coarse
    if W < w or H < h or H - STATUS_BAR_TOP < bh:
        return None
    roi = frame[STATUS_BAR_TOP:H, :]
    rh, rw = roi.shape[:2]
    s_w, s_h = rw // scale, rh // scale
    if s_w < s_tpl.shape[1] or s_h < s_tpl.shape[0]:
        return None
    s_roi = cv2.resize(roi, (s_w, s_h), interpolation=cv2.INTER_AREA)
    res = cv2.matchTemplate(s_roi, s_tpl, cv2.TM_SQDIFF, mask=s_msk)
    _, _, min_loc, _ = cv2.minMaxLoc(res)
    cx, cy = int(min_loc[0]) * scale, int(min_loc[1]) * scale
    ys, xs, values = ref
    ys_s, xs_s, vals_s = ys[::8], xs[::8], values[::8]
    max_x, max_y = int(xs.max()), int(ys.max())
    best_s, bx, by = -1.0, cx, cy
    radius = scale + 1
    for dy in range(-radius, radius + 1):
        y = cy + dy
        if y < 0 or y + max_y >= H:
            continue
        for dx in range(-radius, radius + 1):
            x = cx + dx
            if x < 0 or x + max_x >= W:
                continue
            got = frame[ys_s + y, xs_s + x].astype(np.int16)
            sc = float((np.abs(got - vals_s).max(1) <= tol).mean())
            if sc > best_s:
                best_s, bx, by = sc, x, y
    if best_s < 0:
        return None
    return refine_origin(frame, (bx, by), ref, search=2, tol=tol)


class RemoteScreen:
    """持有采集卡并在 PC2 整屏画面里跟踪 1366×768 游戏客户区，定期复核底部状态栏像素级对齐。"""

    REFINE_MIN = 0.85
    REFINE_MARGIN = 0.05
    REFINE_RETRY_S = 2.0
    REVERIFY_STATUS_S = 30.0
    NO_SIGNAL = ("PC2 没有往 HDMI 输出画面（PC2 屏幕睡眠/关闭，"
                 "或显示器切走 HDMI 输入后 PC2 以为显示器断开）")
    DUMP_EVERY_S = 30.0
    LOG_THROTTLE_S = 15.0

    def __init__(self, cfg: dict, backend_factory=None, clock=time.perf_counter, start: bool = True,
                 status_bar=STATUS_BAR_DIR, dump_dir=None):
        ccfg = cfg["capture"].get("card", {}) or {}
        self.size = tuple(cfg["window"]["client_size"])
        self.expected_size = self.size
        self.screen_size = tuple(ccfg.get("size", [1920, 1080]))
        origin = ccfg.get("client_origin", "auto")
        self.fixed_origin = tuple(int(v) for v in origin) if isinstance(origin, (list, tuple)) else None
        self.min_score = float(ccfg.get("verify_min_score", 0.1))
        self.lost_after_s = float(ccfg.get("lost_after_s", 1.0))
        self.max_frame_age_s = float(ccfg.get("max_frame_age_ms", 500)) / 1000.0
        self.poll_s = float(ccfg.get("poll_ms", 250)) / 1000.0
        self.retry_open_s = float(ccfg.get("retry_open_s", 5.0))
        reopen_raw = float(ccfg.get("reopen_after_s", 6.0))
        self.reopen_after_s = max(reopen_raw, self.max_frame_age_s) if reopen_raw > 0 else 0.0
        self._factory = backend_factory or (lambda: CardBackend(
            ccfg.get("device", 0), self.screen_size, int(ccfg.get("fps", 60)), str(ccfg.get("fourcc", ""))))
        self.clock = clock
        self.backend: CardBackend | None = None
        self.origin: tuple[int, int] | None = self.fixed_origin
        self.score: float | None = None
        self.located = False
        self._bad_since: float | None = None
        self._no_frame_since: float | None = None
        self._open_after = 0.
        self.last_error = ""
        self._last_warn_key = ""
        self._last_warn_at = float("-inf")
        self.status_bar = load_status_bar(Path(status_bar)) if status_bar is not None else None
        self._status_bar_coarse = (load_status_bar_coarse(Path(status_bar)) if status_bar is not None
                                   and self.fixed_origin is None else None)
        self.refined = False
        self._seen_status_bar = False
        self._refine_after = 0.
        self.dump_dir = Path(dump_dir) if dump_dir is not None else None
        self._dump_after = 0.
        self.best_candidate = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        if start:
            self._thread = threading.Thread(target=self._run, name="RemoteScreen", daemon=True)
            self._thread.start()

    def _ensure_backend(self) -> CardBackend | None:
        now = self.clock()
        with self._lock:
            backend = self.backend
        if backend is not None and backend.closed:
            self.last_error = backend.error or "采集卡已断开"
            backend.stop()
            with self._lock:
                if self.backend is backend:
                    self.backend = None
            self._no_frame_since = None
            self._open_after = now + self.retry_open_s
            backend = None
        if backend is None and not self._stop.is_set() and now >= self._open_after:
            try:
                opened = self._factory()
            except Exception as exc:
                self.last_error = str(exc)
                log.error("采集卡：%s", exc)
                self._open_after = now + self.retry_open_s
                return None
            with self._lock:
                adopt = not self._stop.is_set()
                if adopt:
                    self.backend = opened
                    self.last_error = ""
            if not adopt:
                opened.stop()
                return None
            self._no_frame_since = None
            return opened
        return backend

    def tick(self) -> None:
        backend = self._ensure_backend()
        latest = backend.latest() if backend else None
        now = self.clock()
        if latest is None or now - latest[1] > self.max_frame_age_s:
            if backend is not None and self.reopen_after_s > 0:
                if self._no_frame_since is None:
                    self._no_frame_since = now
                elif now - self._no_frame_since >= self.reopen_after_s:
                    stalled = now - self._no_frame_since
                    log.warning("采集卡连续 %.1f 秒无新画面，自动断开并尝试重连", stalled)
                    with self._lock:
                        if self.backend is backend:
                            self.backend = None
                    try:
                        backend.stop()
                    except Exception:
                        log.exception("关闭卡住的采集卡失败")
                    self._no_frame_since = None
                    self._open_after = now + self.retry_open_s
                    self._set_lost("采集卡画面中断，正在自动重连：" + self.NO_SIGNAL, now)
                    return
            else:
                self._no_frame_since = None
            self._set_lost("采集卡没有新画面：" + self.NO_SIGNAL if backend else self.last_error, now)
            return
        self._no_frame_since = None
        raw = latest[0]
        if int(raw[::8, ::8].max()) <= 8:
            self._set_lost("采集卡收到的是整屏黑画面：" + self.NO_SIGNAL, now)
            return
        if (raw.shape[1], raw.shape[0]) != self.screen_size:
            self._set_lost(f"采集画面 {raw.shape[1]}x{raw.shape[0]} 不是 "
                           f"{self.screen_size[0]}x{self.screen_size[1]}", now)
            return
        with self._lock:
            origin = self.origin
        if origin is not None and self.status_bar is not None:
            sb = status_bar_score(raw, origin, self.status_bar)
            if sb >= self.REFINE_MIN:
                with self._lock:
                    self.score, self.located, self._bad_since = sb, True, None
                    self.last_error = ""
                    self._seen_status_bar = True
                if self.fixed_origin is None:
                    self._maybe_refine(raw, now)
                return
        score = self._verify(raw, origin) if origin is not None else -1.
        if score >= self.min_score:
            with self._lock:
                self.score, self.located, self._bad_since = score, True, None
                self.last_error = ""
            if self.fixed_origin is None:
                self._maybe_refine(raw, now)
            return
        with self._lock:
            if self._bad_since is None:
                self._bad_since = now
            still_in_grace = self.located and now - self._bad_since < self.lost_after_s
        if still_in_grace:
            return
        if self.fixed_origin is None:
            if self.status_bar is not None and self._status_bar_coarse is not None:
                sb_found = locate_by_status_bar(raw, self.status_bar, self._status_bar_coarse, self.size)
                if (sb_found is not None and sb_found[2] >= self.REFINE_MIN
                        and sb_found[3] >= self.REFINE_MARGIN):
                    x, y, best, margin = sb_found
                    self.best_candidate = (x, y, round(best, 3))
                    with self._lock:
                        moved = self.origin != (x, y)
                        was_located = self.located
                        self.origin, self.score, self.located, self._bad_since = (x, y), best, True, None
                        self.last_error = ""
                        self.refined, self._seen_status_bar = True, True
                        self._refine_after = now + self.REVERIFY_STATUS_S
                    if moved or not was_located:
                        log.warning("状态栏定位游戏客户区：(%d, %d)，对上 %.3f，领先次好 %.3f",
                                    x, y, best, margin)
                    return
            with self._lock:
                seen_bar = self._seen_status_bar
            if not seen_bar:
                found = locate_client(raw, self.size)
                self.best_candidate = None if found is None else (found[0], found[1], round(found[2], 3))
                if found is not None and found[2] >= self.min_score:
                    with self._lock:
                        moved = self.origin != found[:2]
                        self.origin, self.score, self.located, self._bad_since = found[:2], found[2], True, None
                        self.last_error = ""
                        self.refined, self._refine_after = False, 0.
                    if moved:
                        log.warning("采集画面中找到游戏客户区：(%d, %d) 分数 %.3f", found[0], found[1], found[2])
                    self._maybe_refine(raw, now)
                    return
            else:
                self.best_candidate = None
        self._set_lost("采集画面中找不到游戏窗口（被遮挡、移出屏幕或未启动）"
                       + (f"；最好的候选 {self.best_candidate}" if self.best_candidate else ""), now)
        self._dump(raw, now)

    def _dump(self, raw, now) -> None:
        if self.dump_dir is None or now < self._dump_after:
            return
        self._dump_after = now + self.DUMP_EVERY_S
        try:
            import cv2
            self.dump_dir.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(self.dump_dir / "unlocated.png"), raw)
            log.warning("找不到游戏窗口，整屏画面已存 %s（最好的候选 %s）",
                        self.dump_dir / "unlocated.png", self.best_candidate)
        except Exception:
            log.exception("保存整屏画面失败")

    def _verify(self, raw, origin) -> float:
        x, y = origin
        return max(client_score(raw, (x + dx, y + dy), self.size) for dy in (-1, 0, 1) for dx in (-1, 0, 1))

    def _maybe_refine(self, raw, now) -> None:
        with self._lock:
            origin, refined, due = self.origin, self.refined, now >= self._refine_after
        if self.status_bar is None or not due or origin is None:
            return
        found = refine_origin(raw, origin, self.status_bar)
        if found is None or found[2] < self.REFINE_MIN or found[3] < self.REFINE_MARGIN:
            with self._lock:
                self._refine_after = now + (self.REVERIFY_STATUS_S if refined else self.REFINE_RETRY_S)
            return
        x, y, best, margin = found
        with self._lock:
            before, self.origin, self.refined, self._seen_status_bar = self.origin, (x, y), True, True
            self._refine_after = now + self.REVERIFY_STATUS_S
        if before != (x, y) or not refined:
            log.warning("状态栏精修客户区：(%d, %d) → (%d, %d)，对上 %.3f，领先次好 %.3f",
                        before[0], before[1], x, y, best, margin)

    def _set_lost(self, reason: str, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        key = reason.split("；")[0]
        with self._lock:
            was_located = self.located
            should_log = was_located or (key != self._last_warn_key and now - self._last_warn_at >= self.LOG_THROTTLE_S)
            if should_log:
                self._last_warn_key, self._last_warn_at = key, now
            self.located = False
            self.last_error = reason
        if was_located:
            log.warning("双机：游戏客户区丢失：%s", reason)
        elif should_log:
            log.warning("双机：%s", reason)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("双机画面检查失败")
            self._stop.wait(self.poll_s)

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        with self._lock:
            backend, self.backend = self.backend, None
        if backend:
            backend.stop()

    def foreground(self) -> bool:
        with self._lock:
            return self.located

    def client_origin(self) -> tuple[int, int] | None:
        with self._lock:
            return self.origin if self.located else None

    def latest_raw(self):
        backend = self.backend
        return backend.latest() if backend else None

    def hardware_fps(self) -> float:
        backend = self.backend
        return float(getattr(backend, "fps", 0.0) or 0.0) if backend else 0.0

    def info(self) -> WindowInfo | None:
        with self._lock:
            if not self.located or self.origin is None:
                return None
            x, y = self.origin
            screen = (0, 0, self.screen_size[0], self.screen_size[1])
            return WindowInfo(hwnd=0, title="采集卡（PC2）", class_name="capture-card",
                              client=(x, y, self.size[0], self.size[1]), frame=screen, window=screen,
                              dpi=96, minimized=False, foreground=True)

    def find(self) -> WindowInfo | None:
        return self.info()

    def size_ok(self, info: WindowInfo) -> bool:
        return info.client_size == self.expected_size

    def status(self) -> dict:
        with self._lock:
            return {"located": self.located, "origin": self.origin, "refined": self.refined,
                    "score": None if self.score is None else round(self.score, 3),
                    "fixed_origin": self.fixed_origin is not None, "device_open": self.backend is not None,
                    "error": self.last_error}
