"""复核人工标注的 Foothold/屏幕点对，输出相对坐标比例；不连接游戏。"""
import argparse
import json
import math
from pathlib import Path
import statistics


def calibrate(groups):
    ratios = []
    for group in groups:
        ds = math.dist(group["screen_a"], group["screen_b"])
        dw = math.dist(group["world_a"], group["world_b"])
        if ds <= 0 or not math.isfinite(ds) or not math.isfinite(dw) or dw <= 0:
            raise ValueError("标定点必须为不同的有限坐标")
        ratios.append(dw/ds)
    if len(ratios) < 2:
        raise ValueError("至少需要两组独立点对")
    return {"screen_to_world":statistics.median(ratios), "ratios":ratios, "groups":groups}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("annotations", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    result = calibrate(json.loads(a.annotations.read_text(encoding="utf-8"))["groups"])
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text)
