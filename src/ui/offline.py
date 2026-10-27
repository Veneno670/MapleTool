"""M7自己的离线交换格式；不假定M5/M6的接口或导入生产实现。"""
import copy
import json
import math
from pathlib import Path
import struct
import uuid
import cv2
import numpy as np
from src.ui.contracts import UiSnapshot, UiEvent, FrameView
from src.ui.config_store import validate
from src.ui.route_view import route_view

SCHEMA = "mapletool-m7-offline"
MAX_JSON = 16 * 2**20
MAX_PIXELS = 4 * 2**20
MAX_DECODED = 128 * 2**20


def number(value, field):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(field + "必须是有限数值")
    return value


def topology_check(topology):
    if not isinstance(topology, dict):
        raise ValueError("topology必须是对象")
    platforms = topology.get("platforms", [])
    ropes = topology.get("ropes", [])
    if not isinstance(platforms, list) or len(platforms) > 2000 or not isinstance(ropes, list) or len(ropes) > 2000:
        raise ValueError("地图元素类型或数量错误")
    ids = set()
    for p in platforms:
        if not isinstance(p, dict) or type(p.get("id")) is not int or p["id"] in ids:
            raise ValueError("平台id错误或重复")
        ids.add(p["id"])
        segments = p.get("segments")
        if not isinstance(segments, list) or not 1 <= len(segments) <= 1000:
            raise ValueError("平台必须有有效线段")
        for segment in segments:
            if not isinstance(segment, list) or len(segment) != 4:
                raise ValueError("线段需要四个坐标")
            for v in segment:
                number(v, "线段坐标")
            if segment[0] >= segment[2]:
                raise ValueError("线段x坐标必须递增")
    for rope in ropes:
        if not isinstance(rope, list) or len(rope) != 3:
            raise ValueError("绳梯需要三个坐标")
        for v in rope:
            number(v, "绳梯坐标")
        if rope[1] > rope[2]:
            raise ValueError("绳梯高度顺序错误")


def snapshot_check(data):
    if not isinstance(data, dict):
        raise ValueError("snapshot必须是对象")
    for key in ("system", "combat", "perception", "topology"):
        if not isinstance(data.get(key, {}), dict):
            raise ValueError(key + "必须是对象")
    system, combat, perception = (data.get(k, {}) for k in ("system", "combat", "perception"))
    for obj, fields in [(system, ("allowed", "foreground", "navigation_ready", "admin")),
                        (combat, ("running", "action_running")), (perception, ("stale", "player_found"))]:
        for key in fields:
            if obj.get(key) is not None and type(obj[key]) is not bool:
                raise ValueError(key + "必须是布尔值")
    for obj, fields in [(combat, ("last_tick_ms", "max_tick_ms", "elapsed_s")),
                        (perception, ("fps", "processing_ms", "mob_count")), (system, ("capture_fps",))]:
        for key in fields:
            if obj.get(key) is not None:
                number(obj[key], key)
    stats = combat.get("stats")
    if stats is not None:
        if not isinstance(stats, dict):
            raise ValueError("stats必须是对象或null")
        for key in ("casts", "total_kills", "avg_kills_per_minute"):
            if stats.get(key) is not None:
                number(stats[key], key)
    pose = system.get("pose")
    if pose is not None:
        if not isinstance(pose, dict) or (pose.get("ok") is not None and type(pose["ok"]) is not bool):
            raise ValueError("pose类型错误")
        for key in ("x", "feet_y"):
            if pose.get(key) is not None:
                number(pose[key], "pose." + key)
    for obj, key in [(combat, "stop_reason"), (combat, "strategy"), (perception, "error"), (system, "map_id"), (system, "map_title")]:
        if obj.get(key) is not None and not isinstance(obj[key], str):
            raise ValueError(key + "必须是文本")
    if "anticheat" in system:
        from src.ui.interface_mapping import validate_anticheat
        validate_anticheat(system["anticheat"])
    topology_check(data.get("topology", {}))
    route_view(combat)


def _read_png(root, name, budget):
    if not isinstance(name, str) or Path(name).is_absolute():
        raise ValueError("帧文件必须是包内相对路径")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".png":
        raise ValueError("帧文件越界或不是PNG")
    if path.stat().st_size > 16 * 2**20:
        raise ValueError("帧文件超过16MiB")
    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR" or len(raw) < 24:
        raise ValueError("无效PNG")
    w, h = struct.unpack(">II", raw[16:24])
    if not w or not h or w*h > MAX_PIXELS or w*h*3 > budget[0]:
        raise ValueError("帧尺寸或总解码预算超限")
    pixels = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None or pixels.shape[:2] != (h, w):
        raise ValueError("PNG解码失败")
    budget[0] -= pixels.nbytes
    return pixels


def load_case(path):
    path = Path(path).resolve()
    if path.stat().st_size > MAX_JSON:
        raise ValueError("离线清单超过16MiB")
    try:
        data = json.loads(path.read_text(encoding="utf-8"),
                          parse_constant=lambda s: (_ for _ in ()).throw(ValueError("非有限JSON数值")))
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or type(data.get("version")) is not int or data["version"] != 1:
            raise ValueError("不支持的离线格式版本")
        if data.get("demo") is not True:
            raise ValueError("当前离线包必须标记demo=true，真实数据映射尚未接入")
        resources = data.get("resources")
        if resources is not None:
            from src.ui.resources import validate_resources
            resources = validate_resources(resources)
        validate(data["config"], resources["maps"] if resources else None)
        records = data["records"]
        if not isinstance(records, list) or not 1 <= len(records) <= 2000:
            raise ValueError("离线快照数量须为1–2000")
        previous, budget, images = -1, [MAX_DECODED], {}
        for row in records:
            at = number(row["at_ms"], "at_ms")
            if at < 0 or at <= previous or at > 3_600_000:
                raise ValueError("快照时间必须递增且在一小时内")
            previous = at
            snapshot_check(row["snapshot"])
            row["snapshot"].pop("_frame", None)
            frame = row["snapshot"].get("frame")
            if frame is not None:
                if type(frame["frame_id"]) is not int or frame["frame_id"] < 0:
                    raise ValueError("frame_id必须是非负整数")
                number(frame["timestamp"], "frame.timestamp")
                for key in ("image", "overlay"):
                    if frame.get(key) is not None and frame[key] not in images:
                        images[frame[key]] = _read_png(path.parent, frame[key], budget)
                value = FrameView(frame["frame_id"], frame["timestamp"], images[frame["image"]],
                                  images.get(frame.get("overlay")), frame.get("overlay_frame_id"))
                budget[0] -= value.image.nbytes + (value.overlay.nbytes if value.overlay is not None else 0)
                if budget[0] < 0:
                    raise ValueError("帧副本总预算超限")
                row["snapshot"]["_frame"] = value
        if records[0]["at_ms"] != 0:
            raise ValueError("第一帧必须从0毫秒开始")
        events = data.get("events", [])
        if not isinstance(events, list) or len(events) > 2000:
            raise ValueError("事件数量超过2000")
        previous = -1
        for event in events:
            at = number(event["at_ms"], "event.at_ms")
            if not previous <= at <= records[-1]["at_ms"] or at < 0:
                raise ValueError("事件时间必须有序且位于会话内")
            previous = at
            stamp = number(event["timestamp"], "event.timestamp")
            if not 0 <= stamp <= 253402300799:
                raise ValueError("事件时间戳超限")
            if not isinstance(event["kind"], str) or not isinstance(event["payload"], dict):
                raise ValueError("事件类型或payload错误")
        return data
    except (KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise ValueError("离线包字段缺失或类型错误：" + str(exc)) from exc


def snapshot_from_row(row, now):
    data = row["snapshot"]
    return UiSnapshot(now, *(copy.deepcopy(data.get(k, {})) for k in ("system", "combat", "perception", "topology")),
                      data.get("_frame"))


def save_case(paths, samples, config, events=(), resources=None):
    """导出已发布的快照和事件；新目录/最后写清单，失败不覆盖已有包。"""
    if not 1 <= len(samples) <= 2000:
        raise ValueError("导出需要1–2000个快照")
    if resources is not None:
        from src.ui.resources import validate_resources
        resources = validate_resources(resources)
    validate(config, resources["maps"] if resources else None)
    directory = paths.checked(paths.root / "cases" / uuid.uuid4().hex)
    directory.mkdir(parents=True)
    records = []
    if sum(s.frame.image.nbytes + (s.frame.overlay.nbytes if s.frame.overlay is not None else 0)
           for _, s in samples if s.frame) * 2 > MAX_DECODED:
        raise ValueError("导出帧总预算超限，请缩短会话")
    for index, (at, snapshot) in enumerate(samples):
        data = {k: copy.deepcopy(getattr(snapshot, k)) for k in ("system", "combat", "perception", "topology")}
        snapshot_check(data)
        frame = snapshot.frame
        if frame:
            meta = {"frame_id": frame.frame_id, "timestamp": frame.timestamp, "overlay_frame_id": frame.overlay_frame_id}
            for key, pixels in (("image", frame.image), ("overlay", frame.overlay)):
                if pixels is None:
                    continue
                # Do not deduplicate frame ids: sources can reset numbering between cases.
                name = f"{index:04d}-{key}.png"
                ok, buf = cv2.imencode(".png", pixels)
                if not ok:
                    raise OSError("离线帧编码失败")
                paths.checked(directory / name).write_bytes(buf.tobytes())
                meta[key] = name
            data["frame"] = meta
        records.append({"at_ms": at, "snapshot": data})
    data = {"schema": SCHEMA, "version": 1, "demo": True, "config": copy.deepcopy(config),
            "records": records, "events": list(events), "resources": resources}
    target = paths.checked(directory / "session.json")
    pending = paths.checked(directory / "session.pending.json")
    pending.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    # The same parser validates both exported and imported bundles.
    load_case(pending)
    pending.replace(target)
    return target
