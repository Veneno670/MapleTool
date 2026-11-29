"""相对坐标鼠标标定（固件 3，11-26）：确认 PC2 上相对移动和像素是 1:1。

在 PC1 上运行；工具主程序须先关掉（采集卡和 ESP32 串口同一时间只能被一个程序打开）。
PC2 上游戏要开着、窗口完整可见（光标在游戏里才是手套样子，画面里才找得到）。

    .venv\\Scripts\\python.exe scripts\\diagnostics\\mouse_calibrate.py

步骤：
1. 在采集画面里找到光标；找不到就先往左上角推到底（屏幕 (0,0)），再移到游戏画面中央。
2. 发几组已知的相对位移（大步、小步、斜向、往返），每组在画面里量光标实际移了多少。
3. 再走两段和平时挪鼠标一样的平滑路径（60 次/秒的小步），看终点差多少。
全部误差 ≤ 2px 算通过；不通过多半是 PC2 的「提高指针精确度」没关、指针速度不在中间格，
或装了会给所有鼠标加速的软件。结束时把光标位置写进 .runtime/mouse_position.json，工具启动就知道光标在哪。
"""
from __future__ import annotations

import math
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.anticheat.human_path import HumanMover  # noqa: E402
from src.capture.card import CardBackend, locate_client  # noqa: E402
from src.capture.cursor import CursorFinder  # noqa: E402
from src.common.config import load_config  # noqa: E402
from src.input.esp32_hid import Esp32Hid  # noqa: E402

TOLERANCE_PX = 2.0
SETTLE_S = 0.3          # 发出移动后等这么久再取帧（PC2 显示 + 采集卡约 0.1 秒）


def frame_after(card, t, timeout=2.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        latest = card.latest()
        if latest is not None and latest[1] >= t:
            return latest[0]
        time.sleep(0.01)
    return None


def seen(card, finder, near=None, settle=SETTLE_S):
    frame = frame_after(card, time.perf_counter() + settle)
    hit = None if frame is None else finder.find(frame, near, radius=80)
    return None if hit is None else (hit.x, hit.y)


def main() -> int:
    cfg = load_config()
    ccfg = cfg["capture"].get("card", {})
    size = tuple(ccfg.get("size", [1920, 1080]))
    try:
        card = CardBackend(ccfg.get("device", 0), size, int(ccfg.get("fps", 60)), str(ccfg.get("fourcc", "")))
    except Exception as exc:
        print(f"打不开采集卡：{exc}")
        return 1
    hid = Esp32Hid.from_cfg(cfg["input"].get("esp32", {}))
    try:
        hid.ensure_ready()
    except Exception as exc:
        print(f"连不上 ESP32：{exc}")
        card.stop()
        return 1
    if not hid.relative:
        print(f"ESP32 固件版本 {hid.fw_version} 还是绝对坐标鼠标，请先烧录固件 3（见 firmware/README.md）")
        hid.close()
        card.stop()
        return 1
    finder = CursorFinder()
    mouse = hid.mouse_backend(screen_size=size, client_origin=lambda: (0, 0),
                              store=ROOT / ".runtime" / "mouse_position.json")
    lines, worst = [], 0.0

    def note(text):
        print(text, flush=True)          # 边做边打印：中途出错也看得到前面几步
        lines.append(text)
    try:
        frame = frame_after(card, time.perf_counter(), 3.0)
        if frame is None:
            print("采集卡没有画面")
            return 1
        found = locate_client(frame, tuple(cfg["window"]["client_size"]))
        if found is None:
            print("采集画面里找不到游戏窗口：请在 PC2 上打开游戏、窗口完整可见")
            return 1
        ox, oy = found[0], found[1]
        cw, ch = cfg["window"]["client_size"]
        center = (ox + cw // 2, oy + ch // 2)
        pos = seen(card, finder, settle=0.0)
        if pos is None:
            print("画面里没找到光标：先推到屏幕左上角 (0,0)，再移到游戏画面中央")
            hid.move_rel(-4000, -4000)
            time.sleep(0.3)
            hid.move_rel(*center)
            pos = seen(card, finder, center)
            if pos is None:
                print("还是找不到光标（光标是否在游戏窗口里？）")
                return 1
            note(f"推到 (0,0) 再移 {center}：画面里在 {pos}，差 {math.dist(pos, center):.1f}px")
            worst = max(worst, math.dist(pos, center))
        mouse.resync(pos)
        note(f"起点：{pos}（游戏客户区左上角 {ox},{oy}）")

        def go(target, label):
            nonlocal worst
            before = mouse.cursor()
            mouse.move(*target)
            got = seen(card, finder, target)
            if got is None:
                note(f"{label}：{before} → {target}，画面里没找到光标")
                worst = max(worst, 99.0)
                return
            err = math.dist(got, target)
            worst = max(worst, err)
            moved = (got[0] - before[0], got[1] - before[1])
            want = (target[0] - before[0], target[1] - before[1])
            note(f"{label}：应移 {want}，实际 {moved}，差 {err:.1f}px")
            mouse.resync(got)

        cx, cy = center
        for label, delta in [("右 200", (200, 0)), ("下 150", (0, 150)), ("左 300", (-300, 0)),
                             ("上 200", (0, -200)), ("斜 (+37,-23)", (37, -23)), ("小步 (+5,+3)", (5, 3)),
                             ("回中央", None)]:
            cur = mouse.cursor()
            go(center if delta is None else (cur[0] + delta[0], cur[1] + delta[1]), label)
        mover = HumanMover(mouse, random.Random(7))
        for label, target in [("平滑路径 1", (cx + 380, cy - 180)), ("平滑路径 2", (cx - 420, cy + 160))]:
            start = mouse.cursor()
            mover.move(start, target, lambda: False)
            got = seen(card, finder, target)
            if got is None:
                note(f"{label}：画面里没找到光标")
                worst = max(worst, 99.0)
                continue
            err = math.dist(got, target)
            worst = max(worst, err)
            note(f"{label}：{start} → {target}，{int(math.dist(start, target))}px，终点差 {err:.1f}px")
            mouse.resync(got)
        mouse.flush()
    finally:
        hid.close()
        card.stop()
    ok = worst <= TOLERANCE_PX
    print(f"\n最大误差 {worst:.1f}px：{'通过，相对移动是 1:1' if ok else '不通过'}")
    if not ok:
        print("请检查 PC2：鼠标属性 → 指针选项 → 取消「提高指针精确度」、速度滑块放正中间；"
              "以及有没有给所有鼠标加速的软件")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
