"""雷电术标定录像；只在显式运行的有限实验内施法，不是战斗控制器。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call
from scripts.experiments.collect_frames import coherent_frame


def sampling_summary(meta):
    """用保存帧时间戳核对采样，而不是用请求的fps充当实测值。"""
    stamps = [float(frame["t"]) for frame in meta["frames"]]
    gaps = [b-a for a, b in zip(stamps, stamps[1:])]
    valid = bool(gaps) and all(gap > 0 for gap in gaps)
    fps = (len(stamps)-1)/(stamps[-1]-stamps[0]) if valid else 0
    return {"frames": len(stamps), "saved_fps": fps,
            "max_gap_ms": max(gaps)*1000 if valid else None,
            "at_least_20fps": valid and fps >= 20}


def boundary_trial(label, roi=None):
    """有限单次施法：保存同帧前/后截图、完整录像和采样审计，受击标签须人工填写。"""
    code, raw, _ = call("GET", "/status")
    status = json.loads(raw)
    if code != 200 or not status["allowed"] or not (status.get("window") or {}).get("foreground"):
        raise RuntimeError("标定要求允许控制且游戏在前台")
    before_png, before = coherent_frame()
    code, raw, _ = call("POST", "/experiment", {"steps": [{"tap": "attack", "ms": 50}],
                      "pre_ms": 350, "post_ms": 1400, "fps": 30, "label": label, "roi": roi}, timeout=30)
    result = json.loads(raw)
    if code != 200 or result.get("result", {}).get("error"):
        raise RuntimeError(str(result))
    after_png, after = coherent_frame()
    directory = Path(result["dir"])
    (directory/"before.png").write_bytes(before_png)
    (directory/"after.png").write_bytes(after_png)
    meta = json.loads((directory/"meta.json").read_text(encoding="utf-8"))
    audit = {"label": label, "before": before, "after": after, **result,
             "roi": meta["roi"],
             "sampling": sampling_summary(meta), "actual_hit": None,
             "annotation_status": "requires_manual_target_and_damage_annotation"}
    (directory/"boundary-audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


def experiment(kind, count=1):
    if kind not in ("single", "interval") or not 1 <= count <= 20:
        raise ValueError("kind/count 无效")
    results = []
    for i in range(count):
        code, raw, _ = call("GET", "/status")
        status = json.loads(raw)
        if code != 200 or not status["allowed"] or not (status.get("window") or {}).get("foreground"):
            raise RuntimeError("标定要求允许控制且游戏在前台")
        steps = [{"tap":"attack", "ms":50}]
        if kind == "interval":
            steps = [{"tap":"attack", "ms":50}, {"wait":50}] * 50
        code, raw, _ = call("POST", "/experiment", {"steps":steps, "pre_ms":1500, "post_ms":1500,
                           "fps":30, "label":f"m4-thunderbolt-{kind}-{i+1}"}, timeout=30)
        result = json.loads(raw)
        if code != 200 or result.get("result", {}).get("error"):
            raise RuntimeError(str(result))
        results.append({"before":status["pose"], **result})
        print(result, flush=True)
    out = ROOT/".runtime/m4-work"/f"skill-{kind}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=["single", "interval", "boundary"])
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--label", default="m4-fix-boundary")
    p.add_argument("--roi", help="录像ROI x,y,w,h；同帧前/后截图仍保存全窗口")
    a = p.parse_args()
    roi = [int(v) for v in a.roi.split(",")] if a.roi else None
    print(json.dumps(boundary_trial(a.label, roi), ensure_ascii=False) if a.kind == "boundary" else experiment(a.kind, a.count))
