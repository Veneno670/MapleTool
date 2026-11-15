"""独立素材录制工具：低帧率存游戏原始画面和按键，供离线对比人物/怪物识别。

和主程序是两个进程，互不依赖：主程序照常挂机（或手动操作），本工具只看画面、读按键状态。

为什么不用 OBS：离线验收要原始帧图片，并且要和按键在同一条时间轴上；OBS 录不了按键。
为什么单独做：2026-11-14 那次两分钟录制是每秒约 27 帧整帧编码，游戏明显掉帧。这里：
- 让 WGC 自己按录制帧率推帧（默认每秒 5 帧），不是全速取帧再丢；
- 回调线程只拷贝一帧，JPEG 编码和写盘在另一个线程，队列满了就丢帧，绝不阻塞；
- 进程优先级降到“低于正常”，不做任何识别。

输出目录 ``.runtime/recordings/material_<时间>/``：
- ``frames/000000.jpg``…  游戏 Client Area 原图；
- ``frames.jsonl``  每帧一行：序号、perf_counter 时刻、墙上时间、当时按着的逻辑键；
- ``keys.jsonl``    按键按下/松开事件（约 10ms 轮询一次物理按键状态，手动或程序按的都算）；
- ``meta.json``     参数、键位、时钟对照（用来和主程序运行日志的 monotonic 对齐）。

用法（仓库根目录）::

    .venv\\Scripts\\python.exe -m tools.recorder.record --minutes 15
    Ctrl+C 可随时结束。
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import json
from pathlib import Path
import queue
import shutil
import sys
import threading
import time

import cv2

ROOT = Path(__file__).resolve().parents[2]
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def parse_args(argv=None):
    p = argparse.ArgumentParser(description='低占用录制游戏画面和按键（独立进程）')
    p.add_argument('--fps', type=float, default=5., help='每秒存几帧，默认 5；越高越占资源')
    p.add_argument('--minutes', type=float, default=15., help='录多久后自动停止，默认 15 分钟')
    p.add_argument('--quality', type=int, default=92, help='JPEG 质量，默认 92')
    p.add_argument('--out', default='', help='输出目录，默认 .runtime/recordings/material_<时间>')
    p.add_argument('--min-free-gb', type=float, default=3., help='磁盘剩余低于这么多 GB 就停止')
    p.add_argument('--title', default='', help='只用于自测：按“包含”匹配别的窗口标题，并且不校验窗口类名')
    p.add_argument('--elevated', action='store_true', help=argparse.SUPPRESS)   # 提权后重新启动时自带，结束前停住窗口
    args = p.parse_args(argv)
    if not 0 < args.fps <= 30 or args.minutes <= 0 or not 1 <= args.quality <= 100:
        p.error('fps 须在 (0, 30]，minutes > 0，quality 在 1~100')
    return args


VK = {'LEFT': 0x25, 'UP': 0x26, 'RIGHT': 0x27, 'DOWN': 0x28, 'ALT': 0x12, 'CTRL': 0x11, 'SHIFT': 0x10,
      'SPACE': 0x20, 'ENTER': 0x0D, 'TAB': 0x09, 'ESC': 0x1B, 'INSERT': 0x2D, 'DELETE': 0x2E, 'HOME': 0x24,
      'END': 0x23, 'PAGEUP': 0x21, 'PAGEDOWN': 0x22,
      **{chr(c): c for c in range(0x30, 0x3A)}, **{chr(c): c for c in range(0x41, 0x5B)},
      **{f'F{i}': 0x6F+i for i in range(1, 13)}}


def physical_key_down(name: str) -> bool:
    """2026-11-16：第一版借用了只认 F1~F12 的急停键表，整段素材一个按键都没记到。"""
    vk = VK.get(str(name).upper())
    return bool(vk and ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class KeyState:
    """逻辑键 → 物理键的当前按下状态（GetAsyncKeyState，不装钩子、不发按键）。"""

    def __init__(self, keys: dict, is_down=None):
        self.keys, self.is_down = dict(keys), is_down or physical_key_down
        unknown = sorted(str(v) for v in self.keys.values() if is_down is None and str(v).upper() not in VK)
        if unknown:
            print(f'这些键不在录制器的键表里，不会被记录：{unknown}')

    def down(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, phys in self.keys.items() if self.is_down(str(phys))))


class KeyLogger(threading.Thread):
    """约 10ms 轮询一次，只在状态变化时记一条事件。"""

    def __init__(self, state: KeyState, path: Path, poll_s=.01, clock=time.perf_counter):
        super().__init__(daemon=True, name='RecorderKeys')
        self.state, self.path, self.poll_s, self.clock = state, path, poll_s, clock
        self.current: tuple[str, ...] = ()
        self._halt = threading.Event()

    def step(self, out) -> None:
        now, down = self.clock(), self.state.down()
        for key in sorted(set(down) ^ set(self.current)):
            out.write(json.dumps({'t': round(now, 4), 'key': key, 'down': key in down}) + '\n')
        self.current = down

    def run(self) -> None:
        with self.path.open('w', encoding='utf-8') as out:
            while not self._halt.wait(self.poll_s):
                self.step(out)

    def stop(self) -> None:
        self._halt.set()
        self.join(2.)


class Recorder:
    """取帧方只调 ``offer``（拷贝好的整帧）；``drain`` 在写盘线程里编码落盘。"""

    def __init__(self, directory: Path, quality: int, keys_down, crop=None, max_queue=6, clock=time.perf_counter):
        self.directory, self.quality, self.keys_down, self.crop, self.clock = directory, int(quality), keys_down, crop, clock
        (directory/'frames').mkdir(parents=True, exist_ok=True)
        self.queue: queue.Queue = queue.Queue(maxsize=max_queue)
        self.saved = self.dropped = self.rejected = self.bytes = 0
        self._index = directory/'frames.jsonl'

    def offer(self, image) -> bool:
        try:
            self.queue.put_nowait((image, self.clock(), time.time(), self.keys_down()))
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def drain(self, timeout=.2) -> bool:
        try:
            image, ts, wall, keys = self.queue.get(timeout=timeout)
        except queue.Empty:
            return False
        if self.crop is not None:
            image = self.crop(image)
        if image is None:      # 画面尺寸和窗口对不上（最小化、改分辨率），这帧不要
            self.rejected += 1
            return True
        ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            self.rejected += 1
            return True
        (self.directory/'frames'/f'{self.saved:06d}.jpg').write_bytes(data.tobytes())
        with self._index.open('a', encoding='utf-8') as out:
            out.write(json.dumps({'i': self.saved, 'ts': round(ts, 4), 'wall': round(wall, 3),
                                  'shape': list(image.shape[:2]), 'keys': list(keys)}) + '\n')
        self.saved += 1
        self.bytes += len(data)
        return True


def client_cropper(windows, refresh_s=1.):
    """按当前窗口几何把 WGC 整窗画面裁成 Client Area；对不上返回 None。"""
    from src.window.window_manager import crop_offset
    cache = {'at': -1e9, 'info': None}

    def crop(image):
        now = time.perf_counter()
        if now-cache['at'] > refresh_s:
            cache['at'], cache['info'] = now, windows.info()
        info = cache['info']
        if info is None or info.minimized:
            return None
        offset = crop_offset((image.shape[1], image.shape[0]), info)
        if offset is None:
            return None
        (ox, oy), (cw, ch) = offset, info.client_size
        return image[oy:oy+ch, ox:ox+cw]
    return crop


def start_wgc(hwnd: int, interval_s: float, offer):
    from windows_capture import WindowsCapture
    capture = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd,
                             minimum_update_interval=max(1, int(round(interval_s*1000))))
    state = {'last': -1e9, 'closed': False}

    @capture.event
    def on_frame_arrived(frame, control):
        now = time.perf_counter()
        if now-state['last'] < interval_s*.9:      # 系统不按间隔推帧时兜底，不做多余拷贝
            return
        state['last'] = now
        offer(frame.frame_buffer[:, :, :3].copy())

    @capture.event
    def on_closed():
        state['closed'] = True

    return capture.start_free_threaded(), state


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    sys.path.insert(0, str(ROOT))
    # 2026-11-16 实测：这台机器上非管理员进程建不了采集会话（对任何窗口都报
    # Failed to convert item to GraphicsCaptureItem），主程序能采集是因为它启动时就提权了。这里照做。
    from src.ui.launcher import admin, elevate
    if not admin():
        if elevate([*argv, '--elevated'], module='tools.recorder.record'):
            print('需要管理员权限才能采集游戏画面，已在新窗口里重新启动，请在弹出的确认框里点“是”。')
            return 0
        print('管理员授权被取消，录制没有开始。')
        return 1
    try:
        return record(args)
    finally:
        if args.elevated:
            input('按回车键关闭窗口…')


def record(args) -> int:
    from src.common.config import load_config
    from src.window.window_manager import WindowManager
    from src.window import win32
    win32.enable_dpi_awareness()       # 窗口坐标按物理像素取，和主程序一致
    cfg = load_config()
    if args.title:
        cfg['window'] = dict(cfg['window'], title=args.title, match='contains', class_name='')
    windows = WindowManager(cfg)
    info = windows.info()
    if info is None:
        print(f'没找到游戏窗口「{cfg["window"]["title"]}」，请先打开游戏。')
        return 1
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
    directory = Path(args.out) if args.out else ROOT/'.runtime'/'recordings'/f'material_{datetime.now():%Y%m%d-%H%M%S}'
    keys = KeyState(cfg.get('input', {}).get('keys', {}))
    recorder = Recorder(directory, args.quality, keys.down, crop=client_cropper(windows))
    (directory/'meta.json').write_text(json.dumps({
        'started': datetime.now().isoformat(timespec='seconds'), 'fps': args.fps, 'quality': args.quality,
        'window_title': info.title, 'client_size': list(info.client_size), 'keys': keys.keys,
        'clock': {'perf_counter': time.perf_counter(), 'wall': time.time()},
        'note': 'ts/t 是本进程的 time.perf_counter()；用 clock 这一对数和主程序日志的 monotonic/wall_time 对齐'},
        ensure_ascii=False, indent=1), encoding='utf-8')
    key_log = KeyLogger(keys, directory/'keys.jsonl')
    key_log.start()
    try:
        control, wgc = start_wgc(info.hwnd, 1/args.fps, recorder.offer)
    except Exception as exc:
        key_log.stop()
        print(f'无法开始采集游戏窗口：{exc}')
        return 1
    print(f'开始录制：每秒 {args.fps:g} 帧，最长 {args.minutes:g} 分钟，Ctrl+C 结束。\n输出：{directory}')
    started = report = time.perf_counter()
    reason = '到时间'
    try:
        while time.perf_counter()-started < args.minutes*60:
            recorder.drain()
            now = time.perf_counter()
            if wgc['closed']:
                reason = '游戏窗口已关闭'
                break
            if now-report >= 10:
                report = now
                free = shutil.disk_usage(directory).free/2**30
                print(f'  {int(now-started)//60:02d}:{int(now-started)%60:02d}  已存 {recorder.saved} 帧 '
                      f'{recorder.bytes/2**20:.0f}MB  丢帧 {recorder.dropped}  无效 {recorder.rejected}  磁盘剩余 {free:.0f}GB')
                if free < args.min_free_gb:
                    reason = '磁盘空间不足'
                    break
    except KeyboardInterrupt:
        reason = '手动结束'
    finally:
        try:
            control.stop()
        except Exception:
            pass
        while recorder.drain(timeout=0.):
            pass
        key_log.stop()
    seconds = time.perf_counter()-started
    print(f'录制结束（{reason}）：{seconds/60:.1f} 分钟，{recorder.saved} 帧，{recorder.bytes/2**20:.0f}MB，'
          f'丢帧 {recorder.dropped}，无效 {recorder.rejected}。\n目录：{directory}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
