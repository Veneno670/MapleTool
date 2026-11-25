"""双机模式：游戏在 PC2，画面经采集卡（DirectShow/UVC）进 PC1。

- ``CardBackend``：后台线程持续读采集卡整屏画面（PC2 的整个桌面），只保留最新一帧。
- ``locate_client``：在整屏画面里找出 1366×768 游戏客户区的位置（窗口边缘是贯穿整段的直线，
  壁纸/游戏纹理不是）。
采集卡设备需要管理员权限才能打开（GC553 非管理员报 0x80070005）。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

EDGE_DIFF = 18          # 灰度差超过它算一个“边缘像素”
SIDE_OFFSET = 3         # 与平行线比较：真窗口边是一条线，旁边 3px 不该同样强


class CardBackend:
    """OpenCV CAP_DSHOW 读采集卡；读帧线程只做解码与引用替换，裁剪在取帧时进行。"""

    name = "card"

    def __init__(self, device: int | str = 0, size=(1920, 1080), fps: int = 60, fourcc: str = ""):
        self.device, self.size, self.fps_req, self.fourcc = device, tuple(size), int(fps), str(fourcc or "")
        self._lock = threading.Lock()
        self._raw: np.ndarray | None = None
        self._ts = 0.0
        self._id = 0
        self.min_copy_s = 0.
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
            if now - self._ts < self.min_copy_s:
                continue
            if frame.ndim == 2 or frame.shape[2] != 3:
                frame = frame[:, :, :3] if frame.ndim == 3 else np.dstack([frame] * 3)
            with self._lock:
                self._raw, self._ts = frame, now
                self._id += 1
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


# ---- 在整屏画面里找游戏客户区 ----

def _gray(frame: np.ndarray) -> np.ndarray:
    return frame.astype(np.int16).sum(axis=2) // 3 if frame.ndim == 3 else frame.astype(np.int16)


def _line_fraction(edge: np.ndarray, length: int, axis: int) -> np.ndarray:
    """edge 为布尔边缘图；返回每个起点处、沿 axis 长 length 的线段上边缘像素的占比。"""
    c = np.cumsum(edge, axis=axis, dtype=np.int32)
    pad = [(0, 0), (0, 0)]
    pad[axis] = (1, 0)
    c = np.pad(c, pad)
    if axis == 0:
        return (c[length:, :] - c[:-length, :]) / float(length)
    return (c[:, length:] - c[:, :-length]) / float(length)


def _line_scores(gray: np.ndarray, size: tuple[int, int]):
    """vert[y, k]：第 k 与 k+1 列之间、从 y 起长 h 的竖线强度；horz[k, x] 同理（横线）。

    强度 = 线上边缘像素占比 − 两侧平行线占比的较大者，纹理区两边一样强会被抵掉。"""
    w, h = size
    gx = np.abs(np.diff(gray, axis=1)) > EDGE_DIFF      # (H, W-1)，第 k 列在 k|k+1 之间
    gy = np.abs(np.diff(gray, axis=0)) > EDGE_DIFF      # (H-1, W)
    vf = _line_fraction(gx, h, 0)                       # (H-h+1, W-1)
    hf = _line_fraction(gy, w, 1)                       # (H-1, W-w+1)
    o = SIDE_OFFSET
    vs = np.full_like(vf, -1.0)
    vs[:, o:-o] = vf[:, o:-o] - np.maximum(vf[:, :-2 * o], vf[:, 2 * o:])
    hs = np.full_like(hf, -1.0)
    hs[o:-o, :] = hf[o:-o, :] - np.maximum(hf[:-2 * o, :], hf[2 * o:, :])
    return vs, hs


def locate_client(frame: np.ndarray, size=(1366, 768)) -> tuple[int, int, float] | None:
    """返回 (x, y, score)：客户区左上角在整屏画面中的位置；score 为最弱一条边的强度（0~1）。

    贴着屏幕边缘的那条边不存在，按其余边计；至少要三条边。找不到返回 None。"""
    H, W = frame.shape[:2]
    w, h = size
    if W < w or H < h:
        return None
    vs, hs = _line_scores(_gray(frame), size)
    ny, nx = H - h + 1, W - w + 1
    ys, xs = np.arange(ny)[:, None], np.arange(nx)[None, :]
    count = np.zeros((ny, nx))
    weakest = np.full((ny, nx), np.inf)
    # 左边在 x-1|x 之间（x≥1）；右边在 x+w-1|x+w 之间（x+w≤W-1）
    left_ok = (xs >= 1) & np.ones_like(ys, bool)
    right_ok = (xs + w <= W - 1) & np.ones_like(ys, bool)
    top_ok = (ys >= 1) & np.ones_like(xs, bool)
    bot_ok = (ys + h <= H - 1) & np.ones_like(xs, bool)
    xl = np.clip(xs - 1, 0, W - 2)
    xr = np.clip(xs + w - 1, 0, W - 2)
    yt = np.clip(ys - 1, 0, H - 2)
    yb = np.clip(ys + h - 1, 0, H - 2)
    for ok, val in ((left_ok, vs[ys, xl]), (right_ok, vs[ys, xr]),
                    (top_ok, hs[yt, xs]), (bot_ok, hs[yb, xs])):
        count += ok
        weakest = np.where(ok, np.minimum(weakest, val), weakest)
    # 只看最弱的一条边：三条边对上、第四条落在游戏画面里（例如把状态栏横线当下边、左右偏几像素）都不算
    score = np.where(count >= 3, weakest, -1.)
    y, x = np.unravel_index(int(np.argmax(score)), score.shape)
    best = float(score[y, x])
    return (int(x), int(y), best) if best > 0 else None


def client_score(frame: np.ndarray, origin: tuple[int, int], size=(1366, 768)) -> float:
    """已知位置的边强度（口径同 locate_client）；用于周期性确认窗口没被移动/遮挡（只取几条线，很便宜）。"""
    x, y = origin
    w, h = size
    H, W = frame.shape[:2]
    if x < 0 or y < 0 or x + w > W or y + h > H:
        return -1.
    o = SIDE_OFFSET
    col = lambda k: _gray(frame[y:y + h, k:k + 1])[:, 0]  # noqa: E731
    row = lambda k: _gray(frame[k:k + 1, x:x + w])[0]     # noqa: E731

    def frac(get, k):  # k|k+1 两条相邻线之间的边缘占比
        return float((np.abs(get(k) - get(k + 1)) > EDGE_DIFF).mean())

    def side(get, k, limit):  # k|k+1 之间的线 − 两侧平行线
        if k - o < 0 or k + 1 + o >= limit:
            return None
        return frac(get, k) - max(frac(get, k - o), frac(get, k + o))

    vals = [v for v in (side(col, x - 1, W) if x >= 1 else None,
                        side(col, x + w - 1, W) if x + w <= W - 1 else None,
                        side(row, y - 1, H) if y >= 1 else None,
                        side(row, y + h - 1, H) if y + h <= H - 1 else None) if v is not None]
    return float(min(vals)) if len(vals) >= 3 else -1.


STATUS_BAR_DIR = Path(__file__).resolve().parents[2] / "data/templates/capture"
STATUS_BAR_TOP = 700     # 模板覆盖客户区第 700~767 行（底部状态栏）


def load_status_bar(directory: Path = STATUS_BAR_DIR):
    """底部状态栏参考图（46 张单机截图的逐像素中位数）与掩码（各截图里都不变、且靠近边缘的像素）。"""
    import cv2
    image = cv2.imread(str(directory / "status_bar.png"))
    mask = cv2.imread(str(directory / "status_bar_mask.png"), cv2.IMREAD_GRAYSCALE)
    if image is None or mask is None:
        return None
    ys, xs = np.nonzero(mask > 127)
    return ys + STATUS_BAR_TOP, xs, image[ys, xs].astype(np.int16)


def refine_origin(frame: np.ndarray, origin: tuple[int, int], ref, search: int = 3, tol: int = 8):
    """在边缘找到的位置附近 ±search px 内，用状态栏固定像素逐像素对齐。

    窗口左/右/下各有 1px 边框，游戏画面最外一列有时和边框颜色接近，只看边缘会差 1px；
    这里返回 (x, y, best, margin)：best 为对上的固定像素占比，margin 为与次好位置的差。"""
    ys, xs, values = ref
    H, W = frame.shape[:2]
    scores = []
    for dy in range(-search, search + 1):
        for dx in range(-search, search + 1):
            x, y = origin[0] + dx, origin[1] + dy
            if x < 0 or y < 0 or x + int(xs.max()) >= W or y + int(ys.max()) >= H:
                continue
            got = frame[ys + y, xs + x].astype(np.int16)
            scores.append((float((np.abs(got - values).max(1) <= tol).mean()), x, y))
    if len(scores) < 2:
        return None
    scores.sort(reverse=True)
    (best, x, y), second = scores[0], scores[1][0]
    return x, y, best, best - second


class RemoteScreen:
    """双机模式下替代 WindowManager：持有采集卡，并在 PC2 整屏画面里跟踪游戏客户区。

    接口与 WindowManager 一致（find/info/size_ok），另有 foreground()/client_origin()/latest_raw()/status()。
    PC1 无法知道 PC2 的焦点：只要客户区四边仍然对得上（没被移动、遮挡、最小化），就当作在前台。
    边缘只能定到 ±1px（窗口 1px 边框），进游戏后再用底部状态栏精修到像素级（登录界面没有状态栏，等进游戏）。
    """

    HWND = 1  # 占位句柄：界面/桥接只要求它是非零整数；双机模式不会拿它调 Win32
    REFINE_MIN = 0.85        # 状态栏固定像素对上的占比（11-24 实测正确位置 0.96，登录界面 0.02）
    REFINE_MARGIN = 0.05     # 与次好位置至少差这么多（实测差 0.11）
    REFINE_RETRY_S = 2.0
    NO_SIGNAL = ("PC2 没有往 HDMI 输出画面（PC2 屏幕睡眠/关闭，"
                 "或显示器切走 HDMI 输入后 PC2 以为显示器断开）")

    DUMP_EVERY_S = 30.0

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
        self.poll_s = float(cfg["capture"].get("window_refresh_ms", 250)) / 1000.0
        self.retry_open_s = float(ccfg.get("retry_open_s", 5.0))
        self._factory = backend_factory or (lambda: CardBackend(
            ccfg.get("device", 0), self.screen_size, int(ccfg.get("fps", 60)), str(ccfg.get("fourcc", ""))))
        self.clock = clock
        self.backend: CardBackend | None = None
        self.origin: tuple[int, int] | None = self.fixed_origin
        self.score: float | None = None
        self.located = False
        self._bad_since: float | None = None
        self._open_after = 0.
        self.last_error = ""
        self.hwnd: int | None = None
        self.status_bar = (load_status_bar(Path(status_bar)) if status_bar is not None
                           and self.fixed_origin is None else None)
        self.refined = False
        self._refine_after = 0.
        self.dump_dir = Path(dump_dir) if dump_dir is not None else None
        self._dump_after = 0.
        self.best_candidate = None   # 找不到时最好的候选 (x, y, 分数)，便于判断差在哪
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        if start:
            self._thread = threading.Thread(target=self._run, name="RemoteScreen", daemon=True)
            self._thread.start()

    # ---- 后台：打开设备、确认/重新寻找客户区 ----
    def _ensure_backend(self) -> CardBackend | None:
        now = self.clock()
        if self.backend is not None and self.backend.closed:
            self.last_error = self.backend.error or "采集卡已断开"
            self.backend.stop()
            self.backend = None
            self._open_after = now + self.retry_open_s
        if self.backend is None and now >= self._open_after:
            try:
                self.backend = self._factory()
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
                log.error("采集卡：%s", exc)
                self._open_after = now + self.retry_open_s
        return self.backend

    def tick(self) -> None:
        backend = self._ensure_backend()
        latest = backend.latest() if backend else None
        now = self.clock()
        if latest is None or now - latest[1] > self.max_frame_age_s:
            self._set_lost("采集卡没有新画面：" + self.NO_SIGNAL if backend else self.last_error)
            return
        raw = latest[0]
        if int(raw[::8, ::8].max()) <= 8:
            # PC2 桌面有任务栏，正常不会整屏全黑；游戏过图只黑客户区
            self._set_lost("采集卡收到的是整屏黑画面：" + self.NO_SIGNAL)
            return
        if (raw.shape[1], raw.shape[0]) != self.screen_size:
            self._set_lost(f"采集画面 {raw.shape[1]}x{raw.shape[0]} 不是 "
                           f"{self.screen_size[0]}x{self.screen_size[1]}")
            return
        origin = self.origin
        score = self._verify(raw, origin) if origin is not None else -1.
        if score >= self.min_score:
            with self._lock:
                self.score, self.located, self._bad_since = score, True, None
                self.hwnd, self.last_error = self.HWND, ""
            self._maybe_refine(raw, now)
            return
        if self._bad_since is None:
            self._bad_since = now
        if self.located and now - self._bad_since < self.lost_after_s:
            return  # 短暂对不上（过图黑屏、特效）先不算丢
        if self.fixed_origin is None:
            found = locate_client(raw, self.size)
            self.best_candidate = None if found is None else (found[0], found[1], round(found[2], 3))
            if found is not None and found[2] >= self.min_score:
                with self._lock:
                    moved = self.origin != found[:2]
                    self.origin, self.score, self.located, self._bad_since = found[:2], found[2], True, None
                    self.hwnd, self.last_error = self.HWND, ""
                    self.refined, self._refine_after = False, 0.
                if moved:
                    log.warning("采集画面中找到游戏客户区：(%d, %d) 分数 %.3f", found[0], found[1], found[2])
                self._maybe_refine(raw, now)
                return
        self._set_lost("采集画面中找不到游戏窗口（被遮挡、移出屏幕或未启动）"
                       + (f"；最好的候选 {self.best_candidate}" if self.best_candidate else ""))
        self._dump(raw, now)

    def _dump(self, raw, now) -> None:
        """找不到窗口时留一张整屏画面（每 30 秒最多一张，只保留最新），用来看 PC2 当时是什么样。"""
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
        """边缘复核允许 ±1px：精修后的真实位置，边缘分数可能略低于差 1px 的边框位置。"""
        x, y = origin
        return max(client_score(raw, (x + dx, y + dy), self.size) for dy in (-1, 0, 1) for dx in (-1, 0, 1))

    def _maybe_refine(self, raw, now) -> None:
        if self.status_bar is None or self.refined or now < self._refine_after or self.origin is None:
            return
        self._refine_after = now + self.REFINE_RETRY_S
        found = refine_origin(raw, self.origin, self.status_bar)
        if found is None or found[2] < self.REFINE_MIN or found[3] < self.REFINE_MARGIN:
            return  # 登录/读图/全屏界面看不到状态栏，过一会儿再试
        x, y, best, margin = found
        with self._lock:
            before, self.origin, self.refined = self.origin, (x, y), True
        log.warning("状态栏精修客户区：(%d, %d) → (%d, %d)，对上 %.3f，领先次好 %.3f",
                    before[0], before[1], x, y, best, margin)

    def _set_lost(self, reason: str) -> None:
        with self._lock:
            if self.located:
                log.warning("双机：游戏客户区丢失：%s", reason)
            elif reason.split("；")[0] != self.last_error.split("；")[0]:
                log.warning("双机：%s", reason)   # 没连上时原因变了才记一次，不刷屏
            self.located, self.hwnd = False, None
            self.last_error = reason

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
        if self.backend:
            self.backend.stop()

    # ---- WindowManager 兼容接口 ----
    def find(self) -> int | None:
        return self.hwnd

    def foreground(self) -> bool:
        return self.located

    def client_origin(self) -> tuple[int, int] | None:
        with self._lock:
            return self.origin if self.located else None

    def latest_raw(self):
        backend = self.backend
        return backend.latest() if backend else None

    def info(self):
        from src.window.window_manager import WindowInfo
        with self._lock:
            if not self.located or self.origin is None:
                return None
            x, y = self.origin
            screen = (0, 0, self.screen_size[0], self.screen_size[1])
            return WindowInfo(hwnd=self.HWND, title="采集卡（PC2）", class_name="capture-card",
                              client=(x, y, self.size[0], self.size[1]), frame=screen, window=screen,
                              dpi=96, minimized=False, foreground=True)

    def size_ok(self, info) -> bool:
        return info.client_size == self.expected_size

    def status(self) -> dict:
        with self._lock:
            return {"located": self.located, "origin": self.origin, "refined": self.refined,
                    "score": None if self.score is None else round(self.score, 3),
                    "fixed_origin": self.fixed_origin is not None, "device_open": self.backend is not None,
                    "error": self.last_error}
