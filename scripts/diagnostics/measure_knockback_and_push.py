"""人物被击飞距离（4 种场景）+ 冰咆哮推拉怪物距离 + 第一批改动健康度 一键实测分析脚本。

用法：
  .venv/Scripts/python.exe scripts/diagnostics/measure_knockback_and_push.py
  .venv/Scripts/python.exe scripts/diagnostics/measure_knockback_and_push.py --run-dir .runtime/run_logs/<目录> --events .runtime/combat/<事件文件>

说明：
  1. 建议测试前临时开启 diagnostics.mob_tracks: true（可获得 30Hz 逐帧人物与怪物精确世界坐标）；
     测试结束后再改回 false 省磁盘。
  2. 即使没开 mob_tracks，本脚本仍可从 perception + events 日志分析人物击飞与第一批改动健康度。
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / ".runtime"

MOB_NAMES = {
    "8140500": "火焰猎犬",
    "7130001": "猎犬",
    "5100002": "火精灵",
    "4230108": "小猎犬",
    "5120001": "红独角狮",
}

SCENARIO_LABELS = {
    "no_key": "1) 不按方向键被击飞",
    "key_same": "2a) 按住方向键·与击飞同向",
    "key_opposite": "2b) 按住方向键·与击飞反向（顶怪）",
    "teleport_bump": "3) 瞬移过程/落地被撞飞",
}


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return s[idx]


def _stats_str(vals: list[float], unit: str = "px") -> str:
    if not vals:
        return "无样本"
    return (f"n={len(vals)}  中位={statistics.median(vals):.1f}{unit}  "
            f"平均={statistics.mean(vals):.1f}{unit}  "
            f"p25~p75=[{_pct(vals, 0.25):.1f}, {_pct(vals, 0.75):.1f}]  "
            f"最小~最大=[{min(vals):.1f}, {max(vals):.1f}]{unit}")


def _latest_run_dir() -> Path | None:
    root = RUNTIME / "run_logs"
    if not root.is_dir():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir() and any(d.glob("records-*.jsonl"))]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def _matching_event_files(run_dir: Path, t_min: float, t_max: float,
                          wall_min: float | None, wall_max: float | None) -> list[Path]:
    croot = RUNTIME / "combat"
    if not croot.is_dir():
        return []
    matched = []
    for p in sorted(croot.glob("*-events.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
        # 先按文件名墙钟时间 / mtime 过滤，避免跨重启的旧日志 monotonic 碰巧重叠
        if wall_min is not None and wall_max is not None:
            try:
                stem_dt = datetime.strptime(p.name[:15], "%Y%m%d-%H%M%S").timestamp()
                if stem_dt > wall_max + 60.0 or p.stat().st_mtime < wall_min - 60.0:
                    continue
            except ValueError:
                pass
        first_t = last_t = None
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if not line.strip():
                        continue
                    d = json.loads(line)
                    t = d.get("timestamp")
                    if isinstance(t, (int, float)):
                        if first_t is None:
                            first_t = float(t)
                        last_t = float(t)
        except Exception:
            continue
        if first_t is not None and last_t is not None:
            if not (last_t < t_min - 5.0 or first_t > t_max + 5.0):
                matched.append(p)
    return sorted(matched, key=lambda p: p.name)


def _load_run(run_dir: Path, explicit_events: list[Path]):
    mob_frames = []
    perc_frames = []
    wall_offset = None
    t_min, t_max = math.inf, -math.inf
    wall_min, wall_max = math.inf, -math.inf

    for rec_path in sorted(run_dir.glob("records-*.jsonl")):
        with rec_path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = row.get("kind")
                wt = row.get("wall_time")
                mt = row.get("monotonic")
                if isinstance(wt, (int, float)):
                    wall_min, wall_max = min(wall_min, float(wt)), max(wall_max, float(wt))
                if wall_offset is None and isinstance(wt, (int, float)) and isinstance(mt, (int, float)):
                    wall_offset = float(wt) - float(mt)
                if kind == "mob_tracks":
                    d = row.get("data") or {}
                    ts = d.get("timestamp")
                    if isinstance(ts, (int, float)):
                        t_min, t_max = min(t_min, ts), max(t_max, ts)
                        mob_frames.append(d)
                elif kind == "perception":
                    d = row.get("data") or {}
                    ts = d.get("timestamp")
                    if isinstance(ts, (int, float)):
                        t_min, t_max = min(t_min, ts), max(t_max, ts)
                        perc_frames.append(d)

    mob_frames.sort(key=lambda d: d["timestamp"])
    perc_frames.sort(key=lambda d: d["timestamp"])

    w_lo = wall_min if math.isfinite(wall_min) else None
    w_hi = wall_max if math.isfinite(wall_max) else None
    event_files = explicit_events or (_matching_event_files(run_dir, t_min, t_max, w_lo, w_hi) if math.isfinite(t_min) else [])
    events = []
    for ef in event_files:
        with ef.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    events.sort(key=lambda e: float(e.get("timestamp") or 0.0))
    return mob_frames, perc_frames, events, event_files, wall_offset


def _fmt_clock(ts: float, wall_offset: float | None) -> str:
    if wall_offset is None:
        return f"t={ts:.2f}"
    return datetime.fromtimestamp(ts + wall_offset).strftime("%H:%M:%S.%f")[:-5]


def _extract_player_series(mob_frames, perc_frames):
    """构建人物位置时序（优先 30Hz mob_tracks，缺失时用 perception）。"""
    # 先把 perception 里的视觉 facing 建索引，便于精确补齐
    perc_facing = []
    for p in perc_frames:
        sf = (p.get("self") or {}).get("facing")
        if sf in ("left", "right"):
            perc_facing.append((float(p["timestamp"]), sf))

    src = mob_frames if mob_frames else perc_frames
    series = []
    pf_idx = 0
    for d in src:
        ts = float(d["timestamp"])
        pose = d.get("pose") or {}
        me = d.get("self") or {}
        fw = me.get("feet_world")
        visual = (me.get("position") == "visual" and isinstance(fw, list) and len(fw) == 2
                  and fw[0] is not None and fw[1] is not None)
        if visual:
            x, y = float(fw[0]), float(fw[1])
        elif pose.get("ok") and pose.get("x") is not None and pose.get("feet_y") is not None:
            x, y = float(pose["x"]), float(pose["feet_y"])
        else:
            continue

        # 找最近的视觉朝向
        while pf_idx + 1 < len(perc_facing) and perc_facing[pf_idx + 1][0] <= ts:
            pf_idx += 1
        vis_facing = None
        if pf_idx < len(perc_facing) and abs(perc_facing[pf_idx][0] - ts) <= 0.35:
            vis_facing = perc_facing[pf_idx][1]
        facing = vis_facing or d.get("facing")

        keys = set(d.get("keys") or ())
        mobs = []
        for row in d.get("mobs") or ():
            if isinstance(row, list) and len(row) >= 10 and row[2] is not None and row[3] is not None:
                mobs.append({
                    "track_id": row[0],
                    "mob_id": str(row[1]),
                    "x": float(row[2]),
                    "y": float(row[3]),
                    "action": str(row[6] or ""),
                    "fresh": bool(row[8]),
                    "in_range": bool(row[9]),
                    "score": float(row[12]) if len(row) > 12 and row[12] is not None else 0.0,
                    "hp_empty": bool(row[16]) if len(row) > 16 else False,
                })
        series.append({
            "ts": ts,
            "x": x,
            "y": y,
            "visual": visual,
            "platform": pose.get("platform"),
            "rope": pose.get("rope"),
            "keys": keys,
            "facing": facing,
            "mode": (d.get("context") or {}).get("mode"),
            "mobs": mobs,
        })
    return series


def detect_player_knockbacks(series):
    """检测人物被怪物击飞的完整弧线，并自动归类 4 种场景。"""
    n = len(series)
    if n < 5:
        return []
    events = []
    i = 1
    while i < n - 3:
        prev = series[i - 1]
        cur = series[i]
        dt_step = cur["ts"] - prev["ts"]
        if dt_step <= 0 or dt_step > 0.30 or cur["rope"] is not None or prev["rope"] is not None:
            i += 1
            continue

        # 判断是否发生击飞起跳：
        # 1) 突然向上离地（世界 y 向下为正，起跳 dy <= -6px），且不是按 jump 主动跳
        # 2) 或无方向键时突然横向加速（|vx| >= 170px/s 且非纯瞬移单帧跳变）
        dy_up = cur["y"] - prev["y"]
        dx_step = cur["x"] - prev["x"]
        vx_step = dx_step / dt_step

        # 排除主动按 jump 起跳
        near_jump = any(
            "jump" in series[k]["keys"]
            for k in range(max(0, i - 6), min(n, i + 2))
            if abs(series[k]["ts"] - cur["ts"]) <= 0.25
        )
        # 检查是否刚瞬移（±0.35s 内按过 teleport 或前一步发生单帧 >110px 瞬移）
        near_tp = any(
            "teleport" in series[k]["keys"]
            for k in range(max(0, i - 10), min(n, i + 3))
            if abs(series[k]["ts"] - cur["ts"]) <= 0.35
        )
        tp_jump_before = (i >= 2 and abs(prev["x"] - series[i - 2]["x"]) >= 110.0
                          and (prev["ts"] - series[i - 2]["ts"]) <= 0.12)

        # 纯瞬移本身（单帧横向跳 >=110px 且几乎不离地）跳过，只记录瞬移后被撞出的击飞弧线
        if abs(dx_step) >= 110.0 and dy_up > -5.0:
            i += 1
            continue

        is_arc_start = (not near_jump) and (
            dy_up <= -6.0
            or (abs(vx_step) >= 175.0 and abs(dx_step) >= 12.0 and not (
                ("left" in cur["keys"] and dx_step < 0) or ("right" in cur["keys"] and dx_step > 0)
            ))
        )
        if not is_arc_start:
            i += 1
            continue

        # 追踪击飞弧线直到落地稳定或掉落换台（最长 0.75s）
        start_idx = i - 1
        x0, y0, t0 = prev["x"], prev["y"], prev["ts"]
        plat0 = prev["platform"]
        peak_y = cur["y"]
        end_idx = i
        fell_off = False
        keys_during = set(prev["keys"]) | set(cur["keys"])
        visual_both = prev["visual"]

        for j in range(i, n):
            sj = series[j]
            elapsed = sj["ts"] - t0
            if elapsed > 0.78:
                break
            keys_during |= sj["keys"]
            if sj["y"] < peak_y:
                peak_y = sj["y"]
            end_idx = j
            if plat0 is not None and sj["platform"] is not None and sj["platform"] != plat0 and sj["y"] > y0 + 25.0:
                fell_off = True
                break
            # 回到原地面高度且横向速度回落，视作落地
            if elapsed >= 0.14 and abs(sj["y"] - y0) <= 4.5:
                if j + 1 < n:
                    nxt = series[j + 1]
                    ndt = nxt["ts"] - sj["ts"]
                    if ndt > 0:
                        nvx = (nxt["x"] - sj["x"]) / ndt
                        same_sign = (nxt["x"] - sj["x"]) * (sj["x"] - x0) > 0
                        if (not same_sign) or abs(nvx) < 90.0 or elapsed >= 0.45:
                            break
                else:
                    break

        end = series[end_idx]
        dx_total = end["x"] - x0
        peak_lift = y0 - peak_y  # 正数表示向上弹出像素
        dt_total = end["ts"] - t0
        visual_both = visual_both and end["visual"]

        # 过滤噪声与普通主动跳跃：
        # 怪物撞飞弹起高度通常在 8~38px，普通主动跳跃高达 90~160px（>50px 必为主动跳，直接排除）
        near_mob = None
        if prev["mobs"]:
            same_lvl = [m for m in prev["mobs"] if m["fresh"] and abs(m["y"] - y0) <= 95.0]
            if same_lvl:
                cand = min(same_lvl, key=lambda m: abs(m["x"] - x0))
                if abs(cand["x"] - x0) <= 130.0:
                    near_mob = (cand["mob_id"], round(cand["x"] - x0, 1))

        if abs(dx_total) < 22.0 or peak_lift > 50.0 or (peak_lift < 7.0 and near_mob is None):
            i += 1
            continue

        # 场景分类
        has_left = "left" in keys_during
        has_right = "right" in keys_during
        if near_tp or tp_jump_before:
            scenario = "teleport_bump"
        elif not has_left and not has_right:
            scenario = "no_key"
        elif (has_left and dx_total < 0 and not has_right) or (has_right and dx_total > 0 and not has_left):
            scenario = "key_same"
        elif (has_left and dx_total > 0 and not has_right) or (has_right and dx_total < 0 and not has_left):
            scenario = "key_opposite"
        else:
            scenario = "no_key"

        events.append({
            "t0": t0,
            "t1": end["ts"],
            "dt": round(dt_total, 3),
            "x0": round(x0, 1),
            "x1": round(end["x"], 1),
            "dx": round(dx_total, 1),
            "abs_dx": round(abs(dx_total), 1),
            "lift_px": round(peak_lift, 1),
            "scenario": scenario,
            "keys": sorted(keys_during),
            "visual_exact": visual_both,
            "fell_off": fell_off,
            "near_mob": near_mob,
        })
        i = end_idx + 2
    return events


def detect_ice_strike_pushes(series, combat_events):
    """基于 30Hz mob_tracks 统计冰咆哮命中时对正面/背面怪物的推拉像素距离。"""
    if not series or not any(s["mobs"] for s in series):
        return []

    # 收集所有施法时刻（cast 事件 + attack 按键窗口）
    cast_ts = [float(e["timestamp"]) for e in combat_events if e.get("kind") == "cast" and e.get("timestamp")]

    def _attack_active(t: float, idx: int) -> bool:
        if any(-0.12 <= (t - ct) <= 0.50 for ct in cast_ts):
            return True
        for k in range(max(0, idx - 8), min(len(series), idx + 3)):
            if abs(series[k]["ts"] - t) <= 0.35 and "attack" in series[k]["keys"]:
                return True
        return False

    # 为每只 track_id 构建时间序列
    tracks: dict[int, list[tuple[int, dict]]] = defaultdict(list)
    for idx, s in enumerate(series):
        for m in s["mobs"]:
            if m["fresh"] and not m["action"].lower().startswith("die"):
                tracks[m["track_id"]].append((idx, m))

    pushes = []
    for tid, pts in tracks.items():
        if len(pts) < 6:
            continue
        k = 1
        while k < len(pts) - 4:
            idx0, m0 = pts[k - 1]
            idx1, m1 = pts[k]
            s0, s1 = series[idx0], series[idx1]
            dt = s1["ts"] - s0["ts"]
            if dt <= 0 or dt > 0.20:
                k += 1
                continue
            # 只看人物视觉定位精确、同层、在技能覆盖范围内的受击瞬间
            if not s0["visual"] or abs(m0["y"] - s0["y"]) > 130.0 or abs(m0["x"] - s0["x"]) > 235.0:
                k += 1
                continue
            step_dx = m1["x"] - m0["x"]
            step_vx = step_dx / dt
            hit_action = m1["action"].lower().startswith("hit") and not m0["action"].lower().startswith("hit")
            # 触发条件：处于施法期，且怪物进入 hit 或出现明显瞬间位移（|vx| >= 110px/s）
            if not (_attack_active(s1["ts"], idx1) and (hit_action or abs(step_vx) >= 110.0)):
                k += 1
                continue

            # 追踪接下来 0.15~0.50s 直到怪物被冰冻定住或速度停下
            end_k = k
            settled = False
            for j in range(k + 1, len(pts)):
                idxj, mj = pts[j]
                el = series[idxj]["ts"] - s0["ts"]
                if el > 0.55:
                    break
                end_k = j
                if el >= 0.16 and j + 1 < len(pts):
                    idxn, mn = pts[j + 1]
                    ndt = series[idxn]["ts"] - series[idxj]["ts"]
                    if ndt > 0 and abs(mn["x"] - mj["x"]) <= 2.5:
                        # 连续定住（冰咆哮冰冻特征！）
                        settled = True
                        break

            idx_end, m_end = pts[end_k]
            total_dx = m_end["x"] - m0["x"]
            if abs(total_dx) < 10.0 or abs(total_dx) > 220.0:
                k += 1
                continue
            # 如果既没看到 hit 动作又没在后面冰冻停住，跳过（防止把普通匀速走路当击飞）
            if not hit_action and not settled:
                k += 1
                continue

            px = s0["x"]
            facing = s0["facing"]
            mob_side = "right" if m0["x"] >= px else "left"
            if facing in ("left", "right"):
                relation = "front" if mob_side == facing else "back"
            else:
                relation = "unknown"
            # radial_dx > 0 表示被推离人物；< 0 表示被吸向人物
            radial_dx = total_dx if m0["x"] >= px else -total_dx

            pushes.append({
                "ts": s0["ts"],
                "track_id": tid,
                "mob_id": m0["mob_id"],
                "px": round(px, 1),
                "facing": facing,
                "pre_x": round(m0["x"], 1),
                "post_x": round(m_end["x"], 1),
                "dx": round(total_dx, 1),
                "radial_dx": round(radial_dx, 1),
                "abs_dx": round(abs(total_dx), 1),
                "dt": round(series[idx_end]["ts"] - s0["ts"], 3),
                "relation": relation,
                "settled_frozen": settled,
                "hit_action": hit_action,
            })
            # 跳过本次施法冷却，防止同一发冰咆哮重复计次
            next_k = end_k + 1
            while next_k < len(pts) and series[pts[next_k][0]]["ts"] - s0["ts"] < 0.45:
                next_k += 1
            k = max(k + 1, next_k)
    return pushes


def summarize_batch1_health(perc_frames, mob_frames, combat_events):
    """核对第一批代码改动后的线上运行健康度，及时发现隐藏 BUG。"""
    active_perc = [p for p in perc_frames if (p.get("context") or {}).get("mode") not in ("idle", "paused", None)]
    reasons = Counter(((p.get("self") or {}).get("reason") or "none") for p in active_perc)
    positions = Counter(((p.get("self") or {}).get("position") or "none") for p in active_perc)
    total_active = len(active_perc)

    release_reasons = Counter(e.get("reason") for e in combat_events if e.get("kind") == "cast_release")
    event_counts = Counter(e.get("kind") for e in combat_events)

    # 统计新模型在角色脚底 ±30px 内的火焰猎犬检出（检查特效幻觉是否根除）
    foot_phantoms = 0
    foot_total_frames = 0
    for mf in mob_frames:
        if (mf.get("context") or {}).get("mode") in ("idle", "paused", None):
            continue
        fw = (mf.get("self") or {}).get("feet_world")
        if not fw or fw[0] is None:
            continue
        foot_total_frames += 1
        px, py = float(fw[0]), float(fw[1])
        for row in mf.get("mobs") or ():
            if isinstance(row, list) and len(row) >= 10 and str(row[1]) == "8140500" and row[2] is not None:
                if abs(float(row[2]) - px) <= 30.0 and abs(float(row[3]) - py) <= 40.0 and bool(row[8]):
                    foot_phantoms += 1

    return {
        "total_active_perc": total_active,
        "camera_unavailable": reasons.get("camera_unavailable", 0),
        "visual_frames": positions.get("visual", 0),
        "release_reasons": dict(release_reasons),
        "casts": event_counts.get("cast", 0),
        "kills": event_counts.get("estimated_kill", 0),
        "hurt_step_in": event_counts.get("hurt_step_in", 0),
        "ranged_step_in": sum(1 for e in combat_events if e.get("kind") == "hurt_step_in" and e.get("ranged_threats")),
        "whiff_step_in": event_counts.get("whiff_step_in", 0),
        "pushed_out": sum(1 for e in combat_events if e.get("kind") == "anchor_state" and e.get("reason") == "pushed_out"),
        "off_route": event_counts.get("patrol_off_route", 0),
        "spawn_contact": event_counts.get("spawn_contact", 0),
        "foot_phantoms": foot_phantoms,
        "foot_total_frames": foot_total_frames,
    }


def main():
    parser = argparse.ArgumentParser(description="人物击飞距离 + 冰咆哮推拉距离 + 第一批改动健康度实测报告")
    parser.add_argument("--run-dir", type=Path, default=None, help="指定 run_logs 子目录（默认取最新）")
    parser.add_argument("--events", type=Path, nargs="*", default=[], help="指定 combat events.jsonl（默认自动匹配）")
    parser.add_argument("--json-out", type=Path, default=None, help="可选：把完整明细另存为 JSON")
    args = parser.parse_args()

    run_dir = args.run_dir or _latest_run_dir()
    if run_dir is None or not run_dir.is_dir():
        print("未找到运行日志目录（.runtime/run_logs）", file=sys.stderr)
        sys.exit(1)

    mob_frames, perc_frames, combat_events, event_files, wall_offset = _load_run(run_dir, args.events)
    print("=" * 72)
    print(f"运行目录：{run_dir}")
    print(f"匹配战斗日志：{', '.join(p.name for p in event_files) if event_files else '无'}")
    print(f"数据帧数：mob_tracks={len(mob_frames)} 帧，perception={len(perc_frames)} 帧，战斗事件={len(combat_events)} 条")
    if not mob_frames:
        print("提示：本次运行未开启 diagnostics.mob_tracks（逐帧怪物轨迹），冰咆哮推拉距离需开启后测量。")
    print("=" * 72)

    series = _extract_player_series(mob_frames, perc_frames)

    # ---- 1. 人物被击飞距离 ----
    kbs = detect_player_knockbacks(series)
    print("\n【一、人物被怪物击飞距离统计（px）】")
    if not kbs:
        print("  本次运行未检测到明显的人物击飞弧线。")
    else:
        exact_kbs = [e for e in kbs if e["visual_exact"]]
        print(f"  共检测到 {len(kbs)} 次击飞（其中视觉像素精确={len(exact_kbs)} 次，掉台={sum(e['fell_off'] for e in kbs)} 次）")
        for sc in ("no_key", "key_same", "key_opposite", "teleport_bump"):
            sub_exact = [e["abs_dx"] for e in exact_kbs if e["scenario"] == sc]
            sub_all = [e["abs_dx"] for e in kbs if e["scenario"] == sc]
            lifts = [e["lift_px"] for e in exact_kbs if e["scenario"] == sc]
            print(f"  {SCENARIO_LABELS[sc]}:")
            print(f"    视觉精确水平位移: {_stats_str(sub_exact)}")
            if len(sub_all) > len(sub_exact):
                print(f"    含小地图兜底全量: {_stats_str(sub_all)}")
            if lifts:
                print(f"    向上弹起高度 Δy : {_stats_str(lifts)}")
        print("\n  最近 25 条击飞明细（方便核对手动测试分段）：")
        print(f"  {'时间':10s} {'场景':14s} {'起点→终点':17s} {'水平Δx':>8s} {'弹起Δy':>7s} {'耗时':>6s} {'精':2s} {'掉':2s} {'按键/近怪'}")
        for e in kbs[-25:]:
            t_str = _fmt_clock(e["t0"], wall_offset)
            mob_txt = ""
            if e["near_mob"]:
                mid, mdx = e["near_mob"]
                mob_txt = f" 怪={MOB_NAMES.get(mid, mid)}({mdx:+.0f})"
            print(f"  {t_str:10s} {e['scenario']:14s} {e['x0']:7.1f}→{e['x1']:7.1f} "
                  f"{e['dx']:+7.1f}  {e['lift_px']:5.1f}  {e['dt']:5.2f}s "
                  f"{'✓' if e['visual_exact'] else '·':2s} {'!' if e['fell_off'] else ' ':2s} "
                  f"keys={e['keys']}{mob_txt}")

    # ---- 2. 冰咆哮推拉怪物距离 ----
    pushes = detect_ice_strike_pushes(series, combat_events)
    print("\n【二、冰咆哮推拉怪物距离统计（px；正值=推离人物，负值=拉向人物）】")
    if not pushes:
        print("  暂无冰咆哮推拉样本（需开启 diagnostics.mob_tracks: true 并在实机施放冰咆哮）。")
    else:
        print(f"  共捕获 {len(pushes)} 次有效受击推拉：")
        for rel, title in (("front", "正面（人物面向一侧 · 预期推离为正）"),
                           ("back", "背面（人物背后一侧 · 预期拉近为负）"),
                           ("unknown", "朝向未知")):
            sub = [p for p in pushes if p["relation"] == rel]
            if not sub:
                continue
            print(f"  ▶ {title}:")
            print(f"    全体径向位移: {_stats_str([p['radial_dx'] for p in sub])}")
            by_mob = defaultdict(list)
            for p in sub:
                by_mob[p["mob_id"]].append(p["radial_dx"])
            for mid, vals in sorted(by_mob.items()):
                print(f"      - {MOB_NAMES.get(mid, mid)}({mid}): {_stats_str(vals)}")
        print("\n  最近 20 条推拉明细：")
        print(f"  {'时间':10s} {'怪物':10s} {'面朝':5s} {'侧':5s} {'人x':>7s} {'怪x0→x1':17s} {'径向Δ':>7s} {'冻住'}")
        for p in pushes[-20:]:
            t_str = _fmt_clock(p["ts"], wall_offset)
            mname = MOB_NAMES.get(p["mob_id"], p["mob_id"])
            print(f"  {t_str:10s} {mname:10s} {str(p['facing']):5s} {p['relation']:5s} "
                  f"{p['px']:7.1f} {p['pre_x']:7.1f}→{p['post_x']:7.1f} {p['radial_dx']:+7.1f} "
                  f"{'✓' if p['settled_frozen'] else '·'}")

    # ---- 3. 第一批改动线上健康度自检 ----
    health = summarize_batch1_health(perc_frames, mob_frames, combat_events)
    print("\n【三、第一批改动线上健康度自检】")
    tot = max(1, health["total_active_perc"])
    print(f"  战斗中镜头失焦率 : {health['camera_unavailable']}/{health['total_active_perc']} "
          f"({health['camera_unavailable'] / tot * 100:.1f}%)  | 视觉锁定占比: {health['visual_frames'] / tot * 100:.1f}%")
    print(f"  施法/击杀概览    : 出手={health['casts']} 次  击杀={health['kills']} 只  松键原因={health['release_reasons']}")
    print(f"  远程/打空/边界   : 残怪&远程靠步={health['hurt_step_in']}（含远程威胁={health['ranged_step_in']}）  "
          f"打空自纠偏={health['whiff_step_in']}  撞出界回撤={health['pushed_out']}  掉台={health['off_route']}")
    if health["foot_total_frames"] > 0:
        print(f"  脚底特效幻觉监测 : {health['foot_phantoms']}/{health['foot_total_frames']} 帧出现贴脚火焰猎犬")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps({"knockbacks": kbs, "ice_pushes": pushes, "health": health},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n完整明细已保存：{args.json_out}")


if __name__ == "__main__":
    main()
