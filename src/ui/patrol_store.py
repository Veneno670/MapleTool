"""M7 巡逻路线存储。

默认（data_root=None）写入 M7 预览目录 `.runtime/m7`，用于离线测试与演示；
传入 data_root（正式是仓库的 data/maps）时改用控制台的正式布局
`<data_root>/<地图id>/patrol_routes/<名称>.json`，文件名即路线名，控制台可按名启动。
两条路径共用同一套校验、锁与原子写入。
"""
import copy
import hashlib
import json
import math
import re
import uuid
from contextlib import contextmanager
from pathlib import Path
from src.ui.offline import topology_check


def signature(topology):
    return hashlib.sha256(json.dumps(topology, sort_keys=True).encode()).hexdigest()


def text_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w\-一-龥 ]{1,64}", value) or not value.strip():
        raise ValueError("名称只能含文字、数字、空格、下划线或短横线")
    return value


def finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def check(route):
    if not isinstance(route, dict) or type(route.get("version")) is not int or route["version"] != 1:
        raise ValueError("路线版本错误")
    for key in ("map_id", "name"):
        text_key(route.get(key))
    if not isinstance(route.get("topology_signature"), str):
        raise ValueError("缺少拓扑签名")
    ps, mode = route.get("platforms"), route.get("patrol_mode")
    if not isinstance(ps, list) or len(ps) > 100 or not ((mode in ("single", "anchor") and len(ps) == 1) or (mode == "multi" and len(ps) >= 2)):
        raise ValueError("固定平台/定点须选 1 个，多平台须选至少 2 个")
    anchor = route.get("anchor")
    if anchor is not None:
        # 结构与控制台 patrol_route.check_anchor 一致；这里不导入生产模块（M7 隔离）。
        if mode == "multi" or not isinstance(anchor, dict):
            raise ValueError("anchor 参数只用于单平台模式")
        # 旧路线的定时巡逻、小步追字段读入时忽略（MOB_CHASE §4.6），不报错。
        allowed = {"x", "tolerance_px", "offset_px", "interval_factor", "interval_s", "sweep_laps", "chase_on_platform"}
        if set(anchor) - allowed:
            raise ValueError("anchor 含未知字段")
        for key in ("x", "offset_px", "tolerance_px"):
            value = anchor.get(key)
            if value is not None and not finite(value):
                raise ValueError(f"anchor.{key} 必须是有限数字")
        if anchor.get("tolerance_px") is not None and anchor["tolerance_px"] <= 0:
            raise ValueError("anchor.tolerance_px 必须大于 0")
    chase, flower = route.get("chase_on_platform"), route.get("flower")
    if (chase is not None or flower is not None) and mode == "multi":
        raise ValueError("追怪与吃花只用于单平台模式")
    if chase is not None and type(chase) is not bool:
        raise ValueError("追怪开关必须是 true/false")
    if flower is not None:
        if not isinstance(flower, dict) or set(flower) - {"enabled", "lead_s", "max_wait_s", "retry_s", "tolerance_px", "x"}:
            raise ValueError("flower 格式错误")
        if type(flower.get("enabled", False)) is not bool:
            raise ValueError("吃花开关必须是 true/false")
        for key in ("lead_s", "max_wait_s", "retry_s", "tolerance_px", "x"):
            if flower.get(key) is not None and not finite(flower[key]):
                raise ValueError(f"flower.{key} 必须是有限数字")
        if flower.get("enabled") and mode == "single" and flower.get("x") is None:
            raise ValueError("吃花需要在平台上选择位置")
    ids = set()
    for p in ps:
        if not isinstance(p,dict) or type(p.get("platform_id")) is not int or p["platform_id"] in ids:
            raise ValueError("平台编号错误或重复")
        ids.add(p["platform_id"])
        pick = p.get("pick")
        if not isinstance(pick,list) or len(pick) != 2 or not all(finite(n) for n in pick):
            raise ValueError("点选坐标错误")
        span = p.get("x_range")
        if span is not None and (not isinstance(span,list) or len(span) != 2 or not all(finite(n) for n in span) or span[0] >= span[1]):
            raise ValueError("平台范围错误")


def validate_route(route, topology, map_id):
    check(route); topology_check(topology)
    if route["map_id"] != map_id:
        raise ValueError("路线地图不匹配")
    if route["topology_signature"] != signature(topology):
        raise ValueError("拓扑签名变化，请重新点选平台")
    platforms = {p["id"]: p for p in topology.get("platforms", [])}
    for p in route["platforms"]:
        platform = platforms.get(p["platform_id"])
        if not platform:
            raise ValueError("平台不存在")
        segments = platform["segments"]
        if not any(a <= p["pick"][0] <= c for a,b,c,d in segments):
            raise ValueError("点选不在平台内")
        span = p.get("x_range")
        if span and (span[0] < min(s[0] for s in segments) or span[1] > max(s[2] for s in segments)):
            raise ValueError("范围超出平台")
    edges = topology.get("edges")
    verified = len(route["platforms"]) == 1
    if edges is not None:
        if not isinstance(edges,list) or len(edges)>10000:
            raise ValueError("模拟边数据错误")
        graph = {pid: set() for pid in platforms}
        for edge in edges:
            if not isinstance(edge,list) or len(edge)!=2 or any(type(v) is not int or v not in graph for v in edge):
                raise ValueError("模拟边数据错误")
            graph[edge[0]].add(edge[1])
        ids = [p["platform_id"] for p in route["platforms"]]
        for start, end in zip(ids, ids[1:]+ids[:1]):
            todo, seen = [start], set()
            while todo:
                n = todo.pop()
                if n not in seen:
                    seen.add(n); todo.extend(graph[n]-seen)
            if end not in seen:
                raise ValueError(f"P{start} → P{end} 不可达（含闭环末段）")
        verified = True
    return {"verified": verified, "message": "模拟拓扑可达；掉落回归与耗时未验证" if verified else "未验证：缺少有向路径接口；耗时暂无"}


class PatrolStore:
    """data_root=None 用预览目录；给了 data_root 就用控制台正式布局。"""

    def __init__(self, paths, data_root=None):
        self.paths = paths
        self.data_root = None if data_root is None else Path(data_root).resolve()
        self.root = (self.data_root if self.data_root is not None
                     else paths.checked(paths.root / "patrol_routes"))

    @property
    def formal(self):
        return self.data_root is not None

    def _dir(self, map_id):
        """正式模式按 `<data_root>/<地图>/patrol_routes` 分目录（与控制台一致）。"""
        if not self.formal:
            return self.root
        target = (self.root / text_key(map_id) / "patrol_routes").resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("路线目录超出地图根目录")
        return target

    def _path(self, map_id, name):
        if self.formal:
            from src.combat.patrol.route import check_name
            check_name(name)          # 与控制台同名的合法性判定，避免存了却读不回来
            return self._dir(map_id) / (name + ".json")
        key = hashlib.sha256((text_key(map_id)+"/"+text_key(name)).encode()).hexdigest()
        return self.paths.checked(self.root / (key+".json"))

    def save(self, route, *, expected_revision=None, protect_existing=False):
        with self.mutation():
            if protect_existing:
                target = self._path(route["map_id"],route["name"])
                if target.exists():
                    if expected_revision is None:
                        raise ValueError("已有同名路线，请先载入或使用其他名称")
                    self._check_revision(self.load(route["map_id"],route["name"]), expected_revision)
                elif expected_revision is not None:
                    raise ValueError("原路线已删除或重命名，请刷新后另存")
            return self._save(route)

    @contextmanager
    def mutation(self, map_id=None):
        """写入锁：正式模式按地图分目录，预览模式留在预览根目录。"""
        if self.formal and map_id is not None:
            target = self._dir(map_id)
        else:
            target = self.root
        target.mkdir(parents=True, exist_ok=True)
        lock = target / ".write-lock"
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise ValueError("其他 M7 实例正在修改路线；请稍后重试") from exc
        try:
            yield
        finally:
            lock.rmdir()

    def _save(self, route):
        check(route)
        raw = json.dumps(route,ensure_ascii=False,indent=2)
        if len(raw.encode("utf-8")) > 1024*1024:
            raise ValueError("路线文件过大")
        target = self._path(route["map_id"], route["name"])
        target.parent.mkdir(parents=True,exist_ok=True)
        pending = target.parent / (uuid.uuid4().hex+".pending")
        try:
            pending.write_text(raw,encoding="utf-8")
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
        return copy.deepcopy(route)

    def load(self, map_id, name):
        p = self._path(map_id,name)
        if p.stat().st_size > 1024*1024:
            raise ValueError("路线文件过大")
        r = json.loads(p.read_text(encoding="utf-8")); check(r)
        if r["map_id"] != map_id or r["name"] != name:
            raise ValueError("路线身份不匹配")
        return r

    def list(self, map_id):
        return [r for r in self.catalog()[0] if r["map_id"] == map_id]

    def catalog(self):
        """列出全部路线；正式模式扫 `<地图>/patrol_routes/`，预览模式扫单个目录。"""
        result, errors = [], []
        files = (sorted(self.root.glob("*/patrol_routes/*.json")) if self.formal
                 else sorted(self.root.glob("*.json")))
        if len(files) > 1000:
            errors.append("路线超过 1000 个，仅列出前 1000 个")
        for p in files[:1000]:
            try:
                if not self.formal:
                    p = self.paths.checked(p)
                if p.stat().st_size > 1024*1024:
                    raise ValueError("路线文件过大")
                r = json.loads(p.read_text(encoding="utf-8")); check(r)
                if p != self._path(r["map_id"], r["name"]):
                    raise ValueError("文件名与路线身份不匹配")
                result.append(r)
            except (ValueError,OSError) as exc:
                errors.append(f"{p.name}: {exc}")
        return result, errors

    @staticmethod
    def revision(route):
        return hashlib.sha256(json.dumps(route, sort_keys=True).encode()).hexdigest()

    def _check_revision(self, route, expected):
        if expected is not None and self.revision(route) != expected:
            raise ValueError("路线已被其他操作修改，请刷新后重试")

    def _archive(self, map_id, name):
        """删除走归档目录，不直接销毁用户路线（与控制台同目录时也保留可恢复副本）。"""
        source = self._path(map_id, name)
        trash = (self._dir(map_id) if self.formal else self.paths.checked(self.root)) / ".trash"
        trash.mkdir(exist_ok=True)
        target = trash / (source.stem+"-"+uuid.uuid4().hex+".json")
        source.replace(target)
        return target

    def rename(self, map_id, name, new_name, expected=None):
        text_key(new_name)
        with self.mutation(map_id):
            route = self.load(map_id, name)
            self._check_revision(route, expected)
            if new_name == name:
                return route
            target = self._path(map_id, new_name)
            if target.exists():
                raise ValueError("同一地图已有同名路线，请使用其他名称")
            route["name"] = new_name
            self._save(route)
            try:
                self._archive(map_id, name)
            except OSError:
                target.unlink()  # Roll back our new file; the source remains intact.
                raise
            return route

    def delete(self, map_id, name, expected=None):
        with self.mutation(map_id):
            route = self.load(map_id, name)
            self._check_revision(route, expected)
            return self._archive(map_id, name)
