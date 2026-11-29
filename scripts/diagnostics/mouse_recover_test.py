"""光标找回 / 归位实机测试（11-27）：不用跑整晚，几分钟验证这次修补。

和标定脚本一样：在 PC1 的**管理员** PowerShell 里运行，工具主程序须先关掉；PC2 上游戏开着、窗口完整可见。

    .venv\\Scripts\\python.exe scripts\\diagnostics\\mouse_recover_test.py

用的就是工具里的同一套代码（CursorCheck 核对、IdleMouse.home 归位、HumanMover 平滑路径）：
1. 起点：整屏找到光标，平滑移到游戏中央，核对偏差。
2. 手动挪过（模拟 F9 暂停时动了 PC2 鼠标）：请你用 PC2 的鼠标把光标挪到游戏画面里别处，回车；
   应当整屏找到、两帧确认后纠正；之后平滑移回中央，偏差 ≤2px 才算找回。
3. 挪到游戏外（模拟光标跑出游戏窗口变成箭头）：请你把光标挪到任务栏或桌面上，回车；
   应当整屏找不到 → 推到左上角归位 → 平滑移回中央，偏差 ≤2px。
全部通过后把光标位置写进 .runtime/mouse_position.json。
"""
from __future__ import annotations

import logging
import math
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.anticheat.cursor_check import CursorCheck  # noqa: E402
from src.anticheat.human_path import HumanMover  # noqa: E402
from src.anticheat.idle_mouse import IdleMouse  # noqa: E402
from src.capture.card import CardBackend, locate_client  # noqa: E402
from src.capture.cursor import CursorFinder  # noqa: E402
from src.common.config import load_config  # noqa: E402
from src.common.images import save_png as save  # noqa: E402
from src.input.esp32_hid import Esp32Hid  # noqa: E402

import cv2  # noqa: E402

TOLERANCE_PX = 2.0
OUT = ROOT / ".runtime" / "diagnostics" / "cursor_test"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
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
        print(f"ESP32 固件版本 {hid.fw_version} 不是相对坐标鼠标（固件 3），这个测试不适用")
        hid.close()
        card.stop()
        return 1
    mouse = hid.mouse_backend(screen_size=size, client_origin=lambda: (0, 0),
                              store=ROOT / ".runtime" / "mouse_position.json")
    check = CursorCheck(mouse, card.latest)
    idle = IdleMouse(mouse, lambda: 1, lambda: True, lambda: False, lambda: False, lambda: None,
                     {}, wander=False, check=check)
    mover = HumanMover(mouse, random.Random())
    results: list[tuple[str, bool, str]] = []

    def record(name, ok, detail):
        results.append((name, ok, detail))
        print(f"{'✅' if ok else '❌'} {name}：{detail}", flush=True)

    loose = CursorFinder(max_rms=1e9)
    OUT.mkdir(parents=True, exist_ok=True)

    def why_missing(name, target):
        """找不到时留证：存整帧和目标附近放大图；报目标附近、整屏最像光标的地方各差多少（rms ≤28 才算找到）。"""
        latest = card.latest()
        if latest is None:
            return "（没有画面）"
        frame = latest[0]
        stamp = time.strftime("%H%M%S")
        save(OUT / f"{stamp}_{name}.png", frame)
        x, y = int(target[0]), int(target[1])
        crop = frame[max(0, y - 120):y + 120, max(0, x - 160):x + 160]
        save(OUT / f"{stamp}_{name}_near.png", cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))
        near = loose.find(frame, target, radius=48)
        full = loose.find(frame)
        return (f"（目标附近最像的 rms {near.rms if near else '-'}"
                f"{'' if near is None else f' 在 {(near.x, near.y)}'}，整屏最像的 rms {full.rms} 在 "
                f"{(full.x, full.y)}【{full.kind}】；画面存到 {OUT.name}\\{stamp}_{name}.png）")

    def probe(center):
        """中央找不到时：挪到另外几处再看，分清是「中央那里光标变样」还是「移动不准、光标不在该在的地方」。"""
        cx, cy = center
        for label, pt in [("中央偏右 250", (cx + 250, cy)), ("中央偏上 150", (cx, cy - 150)),
                          ("中央偏左 300 偏下 100", (cx - 300, cy + 100))]:
            mover.move(mouse.cursor(), pt, lambda: False)
            time.sleep(0.3)
            latest = card.latest()
            hit = None if latest is None else check.finder.find(latest[0])
            hit_near = None if latest is None else check.finder.find(latest[0], pt)
            if hit_near is not None:
                print(f"    探测 {label} {pt}：在附近找到，实际 {(hit_near.x, hit_near.y)}，"
                      f"差 {math.dist((hit_near.x, hit_near.y), pt):.1f}px", flush=True)
            elif hit is not None:
                print(f"    探测 {label} {pt}：附近没有，整屏在 {(hit.x, hit.y)}，差 {math.dist((hit.x, hit.y), pt):.1f}px",
                      flush=True)
            else:
                print(f"    探测 {label} {pt}：整屏都没找到 {why_missing('探测_' + label.split()[0], pt)}", flush=True)

    def back_to(center, name):
        """从记账位置平滑移到 center，再核对：偏差 ≤2px 算找回。"""
        start = mouse.cursor()
        mover.move(start, center, lambda: False)
        mouse.flush()
        rec = check.check(name, after=time.perf_counter() + 0.3, timeout=2.0)
        if rec is None or rec["seen"] is None:
            record(name, False, f"{start} → {center}，移完画面里没找到光标 {why_missing(name, center)}")
            probe(center)
            mover.move(mouse.cursor(), center, lambda: False)
            return False
        err = math.dist(rec["seen"], center)
        record(name, err <= TOLERANCE_PX, f"{start} → {center}，移完在 {tuple(rec['seen'])}，差 {err:.1f}px")
        return err <= TOLERANCE_PX

    try:
        first = None
        deadline = time.perf_counter() + 3.0
        while first is None and time.perf_counter() < deadline:
            latest = card.latest()
            first = None if latest is None else latest[0]
            time.sleep(0.05)
        if first is None:
            print("采集卡没有画面")
            return 1
        found = locate_client(first, tuple(cfg["window"]["client_size"]))
        if found is None:
            print("采集画面里找不到游戏窗口：请在 PC2 上打开游戏、窗口完整可见")
            return 1
        cw, ch = cfg["window"]["client_size"]
        center = (found[0] + cw // 2, found[1] + ch // 2 - 60)
        print(f"游戏客户区左上角 {found[0]},{found[1]}；中央点 {center}\n")

        # 1. 起点
        print("【1】起点：整屏找光标")
        rec = check.check("起点", timeout=1.0)
        if rec is None or rec["seen"] is None:
            print(f"  整屏没找到光标，先归位 {why_missing('起点', mouse.cursor() or center)}")
            if not idle.home("起点找不到", force=True):
                print("归位失败")
                return 1
        back_to(center, "起点移到中央")

        # 2. 手动挪过（游戏画面里）
        input("\n【2】请用 PC2 自己的鼠标把光标挪到游戏画面里别处（离中央远一点），挪完松手，回到这里按回车 ")
        before = mouse.cursor()
        rec = check.check("手动挪过", timeout=1.0)
        if rec is None or rec["seen"] is None:
            record("手动挪过后找回", False, "整屏没找到光标（光标是否在游戏画面里、是手套样子？）")
        else:
            record("手动挪过后找回", bool(rec["corrected"]),
                   f"记的 {before}，看到 {tuple(rec['seen'])}（{rec['where']}，两帧确认 {rec['stable']}），"
                   f"{'已纠正' if rec['corrected'] else '没纠正'}")
            back_to(center, "找回后移到中央")

        # 3. 挪到游戏外
        input("\n【3】请用 PC2 的鼠标把光标挪到游戏窗口外（任务栏或桌面），挪完松手，回到这里按回车 ")
        rec = check.check("挪到游戏外", timeout=1.0)
        if rec is not None and rec["seen"] is not None:
            print(f"  画面里还找到了光标 {tuple(rec['seen'])}（光标真的在游戏外吗？），照样测归位")
        t0 = time.perf_counter()
        ok = idle.home("测试：整屏找不到光标", force=True)
        record("归位到左上角", ok and mouse.cursor() == (0, 0), f"用时 {time.perf_counter() - t0:.2f}s")
        if ok:
            back_to(center, "归位后移到中央")
        mouse.flush()
    finally:
        hid.close()
        card.stop()
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n合计 {passed}/{len(results)} 通过" + ("" if passed == len(results) else "，请把上面的输出发给我"))
    return 0 if passed == len(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
