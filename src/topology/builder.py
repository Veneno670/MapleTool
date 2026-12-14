"""由 Bundle 导出的 map.json 构建平台拓扑与动作边。

平台：首尾相连（prev/next 且端点重合）的地板段（x1 < x2）组成一条链；墙段（x1 == x2）断开平台。
动作边由运动学模拟得到，基础常量来自客户端 Physics.wzjson；适用范围见 docs/CLIENT_PHYSICS.md：
  walk_off   走出平台端点自然下落
  down_jump  下跳：同 X 垂直落到下方第一个平台
  jump       助跑跳（左/右），只在下降段判定着陆（平台可从下方穿过）
  climb_up / climb_down  梯绳
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph


@dataclass(frozen=True)
class Physics:
    """运动常量来自客户端 Physics.wzjson（config.derive_physics 填入）；Y 轴向下。

    climb_speed / rope_reach 不在客户端快照中，仍为实测与几何判定值。
    """
    walk_speed: float            # walkSpeed × 移动速度%
    jump_vy0: float              # -jumpSpeed × 跳跃力%
    gravity: float               # gravityAcc
    terminal_fall: float         # fallSpeed
    base_walk_speed: float       # walkSpeed
    walk_force: float            # walkForce
    walk_drag: float             # walkDrag
    float_drag: float            # floatDrag2
    float_coefficient: float     # floatCoefficient
    climb_speed: float
    rope_reach: float
    mass: float = 100.0          # 客户端运动 profile 的默认质量
    map_fs: float = 1.0

    @classmethod
    def from_cfg(cls, p: dict, map_doc: dict | None = None) -> Physics:
        """map_doc 给出时取其 info.fs（客户端 MapInfo 缺省 1）；构图、滤波、控制器必须用同一 fs。"""
        values = {k: float(p[k]) for k in cls.__dataclass_fields__ if k in p}
        if map_doc is not None:
            values["map_fs"] = float(map_doc.get("info", {}).get("fs", values.get("map_fs", 1.0)))
        return cls(**values)

    # ---- 地面 ----
    @property
    def walk_accel(self) -> float:
        """按住方向时的地面加速度 px/s²。"""
        return self.walk_force * self.map_fs / self.mass

    @property
    def walk_decel(self) -> float:
        """松开方向后的地面减速度 px/s²。"""
        return self.walk_drag * self.map_fs / self.mass

    def ground_step(self, vx: float, direction: int, dt: float) -> tuple[float, float]:
        """平地一步，返回 (位移, 新速度)；按住方向向 ±walk_speed 加速，否则按 walkDrag 减速。"""
        target = direction * self.walk_speed
        rate = self.walk_accel if direction and vx * direction < self.walk_speed else self.walk_decel
        nvx = min(vx + rate * dt, target) if vx < target else max(vx - rate * dt, target)
        return (vx + nvx) * 0.5 * dt, nvx

    def walk_distance(self, t: float) -> float:
        """从静止按住方向 t 秒（自游戏开始响应起算）走过的距离。"""
        t_full = self.walk_speed / self.walk_accel
        if t <= t_full:
            return 0.5 * self.walk_accel * max(t, 0.0) ** 2
        return 0.5 * self.walk_speed * t_full + self.walk_speed * (t - t_full)

    def stop_distance(self, vx: float) -> float:
        """以 vx 松开方向后的滑行距离。"""
        return vx * vx / (2 * self.walk_decel)

    def release_overshoot(self, latency_s: float, vx: float | None = None) -> float:
        """决定松键时的读数到最终停点的距离：延迟期间仍以 vx 前进，再按 walkDrag 滑行。"""
        v = self.walk_speed if vx is None else vx
        return v * latency_s + self.stop_distance(v)

    # ---- 跳跃 ----
    @property
    def jump_height(self) -> float:
        return self.jump_vy0 ** 2 / (2 * self.gravity)

    @property
    def jump_apex_time(self) -> float:
        return -self.jump_vy0 / self.gravity

    def trajectory(self, x: float, y: float, vx: float, vy: float, direction: int,
                   dt: float, max_t: float):
        """逐步产生 (t, x0, y0, x1, y1, vx, vy)：普通空中分支下的轨迹（无碰撞）。"""
        t = 0.0
        while t < max_t:
            nx, ny, vx, vy = self.air_step(x, y, vx, vy, direction, dt)
            yield t + dt, x, y, nx, ny, vx, vy
            x, y, t = nx, ny, t + dt

    def jump_arc(self, x: float, y: float, direction: int, dt: float = 1 / 120,
                 drop: float = 0.0) -> list[tuple[float, float, float]]:
        """助跑跳抛物线 [(t, x, y)]：起跳水平速度 = direction × walk_speed，按住方向；
        到下降段越过 y + drop 为止（drop>0 表示落到更低处）。"""
        points = [(0.0, x, y)]
        for t, _, _, nx, ny, _, vy in self.trajectory(x, y, direction * self.walk_speed,
                                                      self.jump_vy0, direction, dt, 10.0):
            points.append((t, nx, ny))
            if vy > 0 and ny >= y + drop:
                break
        return points

    def air_step(self, x: float, y: float, vx: float, vy: float,
                 direction: int, dt: float) -> tuple[float, float, float, float]:
        """普通空中分支（Y 向下）；不适用于游泳、飞行、技能位移或碰撞。

        客户端 VA 0x181BC3AB0；字段、默认 profile 和限制见 CLIENT_PHYSICS.md。
        """
        drag = self.float_drag * self.map_fs
        accel = drag / self.mass
        if vy > self.terminal_fall:
            nvy = max(self.terminal_fall, vy - accel * dt)
        else:
            nvy = min(vy + self.gravity * dt, self.terminal_fall)
        nvx = vx
        if direction:
            sign = 1 if direction > 0 else -1
            cap = self.base_walk_speed / self.walk_force * drag
            if sign * vx < cap:
                nvx = sign * min(sign * vx + 2 * accel * dt, cap)
        else:
            coefficient = 1.0 if nvy >= self.terminal_fall else self.float_coefficient
            delta = accel * coefficient * dt
            nvx = max(vx - delta, 0.0) if vx > 0 else min(vx + delta, 0.0)
        return (x + (vx + nvx) * 0.5 * dt, y + (vy + nvy) * 0.5 * dt, nvx, nvy)


@dataclass(frozen=True)
class BuildParams:
    sample_step: float
    edge_margin: float
    min_drop: float
    min_trigger_width: float
    land_margin: float
    edge_land_penalty: float
    max_down_jump_drop: float
    sim_dt: float
    max_air_time: float
    cost_jump: float
    cost_down_jump: float
    cost_walk_off: float
    cost_climb: float

    @classmethod
    def from_cfg(cls, t: dict) -> BuildParams:
        return cls(**{k: float(t[k]) for k in cls.__dataclass_fields__})


def load_map(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _footholds(doc: dict) -> list[Foothold]:
    return [Foothold(f["id"], f["layer"], f["group"], f["x1"], f["y1"], f["x2"], f["y2"],
                     f["prev"], f["next"], bool(f.get("forbidFallDown", 0)))
            for f in doc["footholds"]]


def build_platforms(footholds: list[Foothold]) -> dict[int, Platform]:
    by_id = {f.id: f for f in footholds}
    floors = [f for f in footholds if f.is_floor]

    def linked_next(f: Foothold) -> Foothold | None:
        n = by_id.get(f.next)
        if n and n.is_floor and (n.x1, n.y1) == (f.x2, f.y2):
            return n
        return None

    has_prev = {n.id for f in floors if (n := linked_next(f))}
    platforms: dict[int, Platform] = {}
    seen: set[int] = set()
    starts = sorted((f for f in floors if f.id not in has_prev), key=lambda f: (f.y1, f.x1))
    for start in starts:
        chain, cur = [], start
        while cur and cur.id not in seen:
            seen.add(cur.id)
            chain.append(cur)
            cur = linked_next(cur)
        pid = len(platforms) + 1
        platforms[pid] = Platform(pid, chain, layer=start.layer)
    # 防御：首尾成环的链（理论上地板不会成环）
    for f in floors:
        if f.id not in seen:
            pid = len(platforms) + 1
            platforms[pid] = Platform(pid, [f], layer=f.layer)
            seen.add(f.id)
    return platforms


def _ropes(doc: dict) -> list[LadderRope]:
    return [LadderRope(r["id"], r["x"], min(r["y1"], r["y2"]), max(r["y1"], r["y2"]),
                       bool(r.get("l", 0)), bool(r.get("uf", 1)))
            for r in doc.get("ladderRopes", [])]


class _Builder:
    def __init__(self, graph: TopologyGraph, phys: Physics, params: BuildParams):
        self.g = graph
        self.phys = phys
        self.p = params
        self.edges: list[Edge] = []
        self.max_y = max(max(s.y1, s.y2) for pl in graph.platforms.values() for s in pl.segments)

    def _add(self, **kw) -> None:
        self.edges.append(Edge(id=len(self.edges) + 1, **kw))

    # ---- 运动学模拟 ----
    def _wall_blocks(self, x0: float, x1: float, ya: float, yb: float) -> bool:
        lo_x, hi_x = min(x0, x1), max(x0, x1)
        lo_y, hi_y = min(ya, yb), max(ya, yb)
        for w in self.g.walls:
            if lo_x < w.x1 < hi_x and min(w.y1, w.y2) < hi_y and max(w.y1, w.y2) > lo_y:
                return True
        return False

    def simulate(self, x: float, y: float, vx: float, vy: float):
        """返回 (着陆平台, 着陆 x, 空中时间) 或 None。只在下降段判定着陆。"""
        dt = self.p.sim_dt
        direction = (vx > 0) - (vx < 0)
        x_far = x + vx * self.p.max_air_time
        cands = [pl for pl in self.g.platforms.values()
                 if pl.x_max >= min(x, x_far) - 1 and pl.x_min <= max(x, x_far) + 1]
        t = 0.0
        while t < self.p.max_air_time and y <= self.max_y + 50:
            nx, ny, vx, vy = self.phys.air_step(x, y, vx, vy, direction, dt)
            if vx and self._wall_blocks(x, nx, y, ny):
                vx, nx = 0.0, x          # 撞墙：水平速度归零，沿墙下落
            if vy > 0:
                for pl in cands:
                    sy = pl.surface_y_at(nx)
                    if sy is not None and y <= sy <= ny:
                        return pl, nx, t + dt
            x, y, t = nx, ny, t + dt
        return None

    def _samples(self, pl: Platform, margin: float) -> list[float]:
        lo, hi = pl.x_min + margin, pl.x_max - margin
        if hi < lo:
            return [(pl.x_min + pl.x_max) / 2]
        n = max(1, int((hi - lo) // self.p.sample_step))
        return [lo + (hi - lo) * i / n for i in range(n + 1)]

    @staticmethod
    def _group(samples: list[tuple[float, int, float, float]], step: float):
        """samples: (起跳x, 目标平台, 落点x, 耗时)；按目标平台把相邻起跳点合并成区间。"""
        groups, cur = [], None
        for x, tgt, lx, cost in samples:
            if cur and cur["target"] == tgt and x - cur["hi"] <= step * 1.5:
                cur["hi"] = x
                cur["land"].append(lx)
                cur["cost"].append(cost)
            else:
                cur = {"target": tgt, "lo": x, "hi": x, "land": [lx], "cost": [cost]}
                groups.append(cur)
        return groups

    # ---- 边生成 ----
    def down_jumps(self) -> None:
        for pl in self.g.platforms.values():
            samples = []
            for x in self._samples(pl, self.p.edge_margin):
                if pl.forbid_fall_down_at(x):
                    continue
                sy = pl.surface_y_at(x)
                below = self.g.platform_below(x, sy + self.p.min_drop, exclude=pl.id)
                if below is None:
                    continue
                if not below.x_min + self.p.land_margin <= x <= below.x_max - self.p.land_margin:
                    continue        # F35：贴着下方平台端点下跳（P7→P18 在 1453，端点 1450），±8 误差即落空
                drop = below.surface_y_at(x) - sy
                if drop > self.p.max_down_jump_drop:   # 落差过大下跳会失效（用户确认，F25）
                    continue
                samples.append((x, below.id, x, self._fall_time(drop)))
            for grp in self._group(samples, self.p.sample_step):
                if grp["hi"] - grp["lo"] < self.p.min_trigger_width:
                    continue
                self._add(source=pl.id, target=grp["target"], action="down_jump",
                          direction="down", takeoff=(grp["lo"], grp["hi"]),
                          landing=(grp["lo"], grp["hi"]),
                          cost=round(self.p.cost_down_jump + max(grp["cost"]), 3))

    def walk_offs(self) -> None:
        by_id = {}
        for pl in self.g.platforms.values():
            for s in pl.segments:
                by_id[s.id] = s
        walls = {w.id: w for w in self.g.walls}
        for pl in self.g.platforms.values():
            for direction in ("left", "right"):
                end_seg = pl.segments[0] if direction == "left" else pl.segments[-1]
                ex, ey = (end_seg.x1, end_seg.y1) if direction == "left" else (end_seg.x2, end_seg.y2)
                link = end_seg.prev if direction == "left" else end_seg.next
                wall = walls.get(link)
                if wall is not None and min(wall.y1, wall.y2) < ey - 1:
                    continue      # 端点接向上的墙：走不出去
                sign = -1 if direction == "left" else 1
                hit = self.simulate(ex + sign * 1.0, ey, sign * self.phys.walk_speed, 0.0)
                if hit is None or hit[0].id == pl.id:
                    continue
                target, lx, t = hit
                trig = (ex - 20, ex) if direction == "right" else (ex, ex + 20)
                # F34：落点贴目标平台端点的走出边不删（可能是唯一通路），但加罚时让规划优先别的边
                edge_land = not (target.x_min + self.p.land_margin <= lx
                                 <= target.x_max - self.p.land_margin)
                self._add(source=pl.id, target=target.id, action="walk_off", direction=direction,
                          takeoff=trig, landing=(lx, lx),
                          cost=round(self.p.cost_walk_off + t
                                     + (self.p.edge_land_penalty if edge_land else 0.0), 3),
                          note="落点贴边" if edge_land else "")

    def jumps(self) -> None:
        vy0 = self.phys.jump_vy0
        for pl in self.g.platforms.values():
            for direction, sign in (("left", -1), ("right", 1)):
                vx = sign * self.phys.walk_speed    # 与 Physics.jump_arc 相同的起跳速度
                samples = []
                for x in self._samples(pl, 0.0):
                    hit = self.simulate(x, pl.surface_y_at(x), vx, vy0)
                    if hit is None or hit[0].id == pl.id:
                        continue
                    # F29：落点贴着目标平台端点时，小地图 ±8 + 起跳误差会落空或滑出窄平台
                    if not (hit[0].x_min + self.p.land_margin <= hit[1]
                            <= hit[0].x_max - self.p.land_margin):
                        continue
                    samples.append((x, hit[0].id, hit[1], hit[2]))
                for grp in self._group(samples, self.p.sample_step):
                    if grp["hi"] - grp["lo"] < self.p.min_trigger_width and len(grp["land"]) < 2:
                        continue
                    self._add(source=pl.id, target=grp["target"], action="jump",
                              direction=direction, takeoff=(grp["lo"], grp["hi"]),
                              landing=(min(grp["land"]), max(grp["land"])),
                              cost=round(self.p.cost_jump + max(grp["cost"]), 3))

    def climbs(self) -> None:
        for r in self.g.ropes:
            bottom = self.g.platform_below(r.x, r.y2, tolerance=10)
            if bottom is None:
                continue
            gap = bottom.surface_y_at(r.x) - r.y2
            reach = self.phys.rope_reach
            if gap > self.phys.jump_height + reach:
                continue
            grab = "walk" if gap <= reach else "jump"
            kind = "梯子" if r.is_ladder else "绳"
            top, best = None, 30.0
            for pl in self.g.platforms.values():
                sy = pl.surface_y_at(r.x)
                if sy is not None and pl.id != bottom.id and abs(sy - r.y1) <= best:
                    top, best = pl, abs(sy - r.y1)
            if top is not None and r.upper_exit:
                length = bottom.surface_y_at(r.x) - top.surface_y_at(r.x)
                t = self.p.cost_climb + length / self.phys.climb_speed
                self._add(source=bottom.id, target=top.id, action="climb_up", direction="up",
                          takeoff=(r.x, r.x), landing=(r.x, r.x), cost=round(t, 3), rope_id=r.id,
                          note=f"{kind}#{r.id} 抓取方式={grab} 底部间隙={gap:.0f}")
                self._add(source=top.id, target=bottom.id, action="climb_down", direction="down",
                          takeoff=(r.x, r.x), landing=(r.x, r.x), cost=round(t * 0.8, 3),
                          rope_id=r.id, note=f"{kind}#{r.id}")
                continue
            # uf=0 悬空锁链/绳梯（如 211042200 底部岩浆坑与中层单链）：爬到顶端附近向左右侧跳落上邻近安全台子
            climb_y = r.y1 + min(12.0, max(2.0, (r.y2 - r.y1) * 0.08))
            climb_len = max(0.0, bottom.surface_y_at(r.x) - climb_y)
            for direction, sign in (("left", -1), ("right", 1)):
                hit = self.simulate(r.x, climb_y, sign * self.phys.walk_speed, self.phys.jump_vy0)
                if hit is None or hit[0].id == bottom.id:
                    continue
                target_pl, lx, air_t = hit
                if not (target_pl.x_min + self.p.land_margin <= lx <= target_pl.x_max - self.p.land_margin):
                    continue
                t = self.p.cost_climb + climb_len / self.phys.climb_speed + air_t + 0.25
                self._add(source=bottom.id, target=target_pl.id, action="climb_jump", direction=direction,
                          takeoff=(r.x, r.x), landing=(round(lx, 1), round(lx, 1)),
                          cost=round(t, 3), rope_id=r.id,
                          note=f"{kind}#{r.id} 顶端侧跳({direction}) 抓取方式={grab}")

    def _fall_time(self, drop: float) -> float:
        g, vt = self.phys.gravity, self.phys.terminal_fall
        t_term = vt / g
        d_term = 0.5 * g * t_term ** 2
        if drop <= d_term:
            return (2 * drop / g) ** 0.5
        return t_term + (drop - d_term) / vt


def build_graph(doc: dict, phys: Physics, params: BuildParams) -> TopologyGraph:
    # MapInfo ctor defaults fs to 1; environment constructor copies it to +0x18.
    phys = replace(phys, map_fs=float(doc.get("info", {}).get("fs", phys.map_fs)))
    footholds = _footholds(doc)
    graph = TopologyGraph(
        map_id=doc["map_id"],
        platforms=build_platforms(footholds),
        ropes=_ropes(doc),
        walls=[f for f in footholds if f.is_wall],
    )
    b = _Builder(graph, phys, params)
    b.walk_offs()
    b.down_jumps()
    b.jumps()
    b.climbs()
    graph.edges = prune_dead_ends(b.edges, graph.platforms)
    return graph


def prune_dead_ends(edges: list[Edge], platforms: dict[int, Platform]) -> list[Edge]:
    """去掉通往「进去出不来」平台的边（如 103010000 的 P51/P52，用户确认无法正常到达）。

    迭代进行：某平台唯一的出边被删后，它自己也会变成死角。
    """
    edges = list(edges)
    while True:
        has_out = {e.source for e in edges}
        dead = {pid for pid in platforms if pid not in has_out}
        kept = [e for e in edges if e.target not in dead]
        if len(kept) == len(edges):
            return [Edge(**{**e.__dict__, "id": i + 1}) for i, e in enumerate(kept)]
        edges = kept
