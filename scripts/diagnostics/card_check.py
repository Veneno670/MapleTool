"""双机采集卡自检（在 PC1 上用管理员 PowerShell 运行；工具主程序须先关掉，采集卡同一时间只能被一个程序打开）。

    .venv\\Scripts\\python.exe scripts\\diagnostics\\card_check.py              # 帧率 + 找游戏窗口
    .venv\\Scripts\\python.exe scripts\\diagnostics\\card_check.py --latency    # 另用 ESP32 鼠标测端到端延迟
    .venv\\Scripts\\python.exe scripts\\diagnostics\\card_check.py --input      # ESP32 鼠标落点精度 + 键盘（PC2 开记事本）

输出在 .runtime/diagnostics/card/：full.png（整屏，红框=找到的客户区）、client.png（裁出的 1366×768）、report.txt。
--latency 会让 ESP32 把 PC2 的鼠标在客户区上方（标题栏）两点间来回移动 10 次，不点击、不按键；
从发出移动到采集画面里光标位置变化的时间 = USB→PC2→显示→采集卡→PC1 的总延迟。
"""
from __future__ import annotations

import argparse
import ctypes
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.capture.card import (CardBackend, RemoteScreen, client_score, load_status_bar,  # noqa: E402
                             locate_client, refine_origin)
from src.common.config import load_config  # noqa: E402

OUT = ROOT / ".runtime/diagnostics/card"


def wait_frames(card, seconds):
    t0, ids, last = time.perf_counter(), set(), None
    while time.perf_counter() - t0 < seconds:
        latest = card.latest()
        if latest is not None:
            ids.add(latest[2])
            last = latest
        time.sleep(0.002)
    return len(ids) / seconds, last


def latency(cfg, card, points, trials=10):
    from src.input.esp32_hid import Esp32Hid
    hid = Esp32Hid.from_cfg(cfg["input"].get("esp32", {}))
    hid.ensure_ready()
    mouse = hid.mouse_backend(screen_size=card.size, client_origin=None)
    results = []
    try:
        for i in range(trials):
            src, dst = points[i % 2], points[(i + 1) % 2]
            mouse.move(*src)
            time.sleep(0.4)
            before = card.latest()[0]
            x, y = dst
            region = (slice(max(0, y - 6), y + 26), slice(max(0, x - 6), x + 26))
            ref = before[region].astype(np.int16)
            sent = time.perf_counter()
            mouse.move(*dst)
            seen_id = card.latest()[2]
            while time.perf_counter() - sent < 0.5:
                frame, ts, fid = card.latest()
                if fid != seen_id:
                    seen_id = fid
                    if np.abs(frame[region].astype(np.int16) - ref).max() > 60:
                        results.append((ts - sent) * 1000)
                        break
                time.sleep(0.0005)
    finally:
        hid.close()
    return results


def cursor_tip(card, mouse, target, park, box=40):
    """把光标从 park 移到 target，在采集画面里找光标箭头尖（变化区域的左上角），返回相对 target 的偏差。"""
    mouse.move(*park)
    time.sleep(0.35)
    ref = card.latest()[0].astype(np.int16)
    mouse.move(*target)
    time.sleep(0.35)
    now = card.latest()[0].astype(np.int16)
    x, y = target
    # 光标尖就是变化区域的左上角：框只往左上留 6px，免得把旁边游戏画面的变化（小地图、按钮闪烁）算进来
    x0, y0 = max(0, x - 6), max(0, y - 6)
    diff = np.abs(now[y0:y + box, x0:x + box] - ref[y0:y + box, x0:x + box]).max(2) > 60
    ys, xs = np.nonzero(diff)
    if not len(xs):
        return None
    return int(xs.min()) + x0 - x, int(ys.min()) + y0 - y


def input_check(cfg, card, x, y, lines):
    """鼠标落点精度（标题栏里 6 个点）+ 键盘：往 PC2 前台的记事本打字并按住 A 1 秒看自动重复。"""
    from src.input.esp32_hid import Esp32Hid
    hid = Esp32Hid.from_cfg(cfg["input"].get("esp32", {}))
    hid.ensure_ready()
    mouse = hid.mouse_backend(screen_size=card.size, client_origin=None)
    try:
        errors = []
        for i, tx in enumerate((150, 350, 550, 750, 950, 1150)):
            ty = y - (22 if i % 2 else 9)                      # 标题栏上下两行，覆盖横竖两个方向
            park = (x + (1250 if tx < 700 else 60), y - 15)
            errors.append(cursor_tip(card, mouse, (x + tx, ty), park))
        got = [e for e in errors if e is not None]
        lines.append(f"鼠标落点偏差（光标尖 − 目标，px）：{errors}"
                     + ("；全部 0 偏差" if got and all(e == (0, 0) for e in got) else ""))
        input("\n键盘测试：请在 PC2 上打开「记事本」并点一下它的编辑区，让记事本在最前面；"
              "\n（不要让游戏在前台，A 是攻击键）准备好后回到这里按回车……")
        for key in "MAPLE":
            hid.send(key, True)
            time.sleep(0.04)
            hid.send(key, False)
            time.sleep(0.06)
        hid.send("SPACE", True); time.sleep(0.04); hid.send("SPACE", False); time.sleep(0.1)
        hid.send("A", True)
        time.sleep(1.0)
        hid.send("A", False)
        time.sleep(0.5)
        cv2.imwrite(str(OUT / "keys.png"), card.latest()[0])
        lines.append("键盘：已发送 MAPLE、空格、按住 A 1 秒；看 keys.png 里记事本——"
                     "maple 后一串 a = PC2 有自动重复（默认），只有一个 a = 已关自动重复")
    finally:
        hid.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--latency", action="store_true", help="用 ESP32 鼠标测端到端延迟")
    ap.add_argument("--input", action="store_true", help="测 ESP32 鼠标落点精度和键盘（需要在 PC2 打开记事本）")
    ap.add_argument("--seconds", type=float, default=5.)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    ccfg = cfg["capture"].get("card", {})
    size = tuple(cfg["window"]["client_size"])
    lines = [f"admin={bool(ctypes.windll.shell32.IsUserAnAdmin())}  {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    try:
        card = CardBackend(ccfg.get("device", 0), tuple(ccfg.get("size", [1920, 1080])),
                           int(ccfg.get("fps", 60)), str(ccfg.get("fourcc", "")))
    except Exception as exc:
        print(f"打不开采集卡：{exc}")
        return 1
    try:
        fps, last = wait_frames(card, args.seconds)
        lines.append(f"采集帧率（不同帧）: {fps:.1f}/s")
        if last is None:
            lines.append("没有收到画面")
            return 1
        full = last[0]
        t = time.perf_counter()
        found = locate_client(full, size)
        lines.append(f"找客户区用时 {1000 * (time.perf_counter() - t):.0f}ms")
        shown = full.copy()
        if found is None or found[2] < float(ccfg.get("verify_min_score", 0.1)):
            lines.append(f"没找到游戏窗口（最好分数 {None if found is None else round(found[2], 3)}）："
                         "游戏须窗口化 1366×768、整个在屏幕内、不被遮挡、不要同时贴两条屏幕边")
        else:
            x, y, score = found
            lines.append(f"客户区左上角 ({x}, {y})，分数 {score:.3f}（≥0.1 可用；偏 5px 复核 "
                         f"{client_score(full, (x + 5, y), size):.3f}）")
            refined = refine_origin(full, (x, y), load_status_bar())
            if refined is not None and refined[2] >= RemoteScreen.REFINE_MIN \
                    and refined[3] >= RemoteScreen.REFINE_MARGIN:
                x, y = refined[:2]
                lines.append(f"状态栏精修后 ({x}, {y})，对上 {refined[2]:.3f}，领先次好 {refined[3]:.3f}")
            else:
                lines.append("没看到底部状态栏（登录/选角界面），位置只精确到 ±1px；进地图后工具会自动精修")
            cv2.rectangle(shown, (x - 1, y - 1), (x + size[0], y + size[1]), (0, 0, 255), 2)
            cv2.imwrite(str(OUT / "client.png"), full[y:y + size[1], x:x + size[0]])
            if args.latency:
                ty = max(5, y - 15)  # 标题栏里，避开游戏自己的光标
                ms = latency(cfg, card, [(x + 200, ty), (x + 600, ty)])
                if ms:
                    ms.sort()
                    lines.append(f"端到端延迟 {len(ms)} 次：中位 {ms[len(ms) // 2]:.0f}ms，"
                                 f"最小 {ms[0]:.0f}ms，最大 {ms[-1]:.0f}ms")
                else:
                    lines.append("端到端延迟：没看到光标移动（PC2 光标被隐藏？）")
            if args.input:
                input_check(cfg, card, x, y, lines)
        cv2.imwrite(str(OUT / "full.png"), shown)
    finally:
        card.stop()
        text = "\n".join(lines)
        print(text)
        (OUT / "report.txt").write_text(text + "\n", encoding="utf-8")
        print(f"\n图片与报告：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
