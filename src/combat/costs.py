"""M5导航耗时先验及在线校准；只调用M3寻路，不修改拓扑成本。"""
from dataclasses import asdict
from copy import copy, deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from src.topology.planner import find_path, landing_x


class CostModel:
    def __init__(self, graph, cfg, path=None, signature: str = ''):
        self.graph = graph
        self.speed = float(cfg['physics']['walk_speed'])
        settings = cfg['costs']
        self.prior = dict(settings['prior'])
        self.alpha = float(settings['ewma_alpha'])
        if (not math.isfinite(self.speed) or self.speed <= 0
                or not math.isfinite(self.alpha) or not 0 < self.alpha <= 1
                or any(not math.isfinite(v) or v < 0 for v in self.prior.values())):
            raise ValueError('耗时先验、走速及EWMA参数无效')
        self.edges = {e.id: e for e in graph.edges}
        self.path = Path(path) if path is not None else None
        # 外部签名之外也锁定地图/拓扑/先验，空签名不能意外复用另一张图。
        payload = [signature, asdict(graph), self.speed, self.prior, self.alpha]
        self.signature = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        self.actions, self.corrections = {}, {}
        self.cache_loaded = False
        self._load()

    def digest(self) -> str:
        """路线缓存使用的成本摘要；样本变化也会使旧规划失效。"""
        payload = [self.signature, self.actions, self.corrections]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def snapshot(self):
        """后台规划使用独立统计快照，避免在线学习中途改变路线成本。"""
        result = copy(self)
        result.actions = deepcopy(self.actions)
        result.corrections = deepcopy(self.corrections)
        result.prior = dict(self.prior)
        result.path = None
        return result

    def _action(self, action, edge_id):
        edge = self.edges.get(edge_id) if edge_id is not None else None
        if edge_id is not None and edge is None:
            raise ValueError('未知拓扑边')
        if edge is not None and action != edge.action:
            raise ValueError('动作与拓扑边不一致')
        return edge

    def _factor(self, action, edge_id):
        key = action or 'walk'
        edge = self.corrections.get(str(edge_id)) if edge_id is not None else None
        # 单边三条样本后替代动作类型修正；不把两种修正重复相乘。
        stat = edge if edge and edge['count'] >= 3 else self.actions.get(key)
        return stat['factor'] if stat else 1.

    def predict_hop(self, action: str | None, walk_px: float, edge_id: int | None = None) -> float:
        edge = self._action(action, edge_id)
        if not math.isfinite(walk_px) or walk_px < 0:
            raise ValueError('步行距离必须为有限非负数')
        if action is None:
            cost = 0.
        elif action in ('jump', 'down_jump', 'walk_off'):
            cost = float(self.prior[action])
        elif action in ('climb_up', 'climb_down'):
            if edge is None:
                raise ValueError('爬绳预测需要边的原始成本')
            cost = edge.cost + self.prior['climb_extra']
        elif edge is not None:
            cost = edge.cost
        else:
            raise ValueError('未知动作')
        # 每跳包括对位步行和边执行；整段派发/回收开销只在predict_leg加一次。
        base = walk_px/self.speed*self.prior['walk_factor'] + cost
        return base*self._factor(action, edge_id)

    def predict_leg(self, pid: int, x: float, goal_pid: int, goal_x: float) -> float | None:
        if (pid not in self.graph.platforms or goal_pid not in self.graph.platforms
                or not all(math.isfinite(v) for v in (x, goal_x))):
            return None
        plan = find_path(self.graph, pid, x, goal_pid, self.speed, goal_x=goal_x)
        if plan is None:
            return None
        total = float(self.prior['leg'])
        for step in plan.steps:
            total += self.predict_hop(step.edge.action, abs(step.walk_to_x-x), step.edge.id)
            x = landing_x(step.edge, step.walk_to_x)
        total += self.predict_hop(None, abs(goal_x-x))
        return total

    def record_hop(self, action: str | None, edge_id: int | None, predicted: float,
                   actual: float, ok: bool) -> None:
        self._action(action, edge_id)
        if (not all(math.isfinite(v) for v in (predicted, actual))
                or predicted <= 0 or actual < 0):
            return
        # 超时值由调用方截尾；失败的短耗时是下界，不能据此降低预算。
        actual = max(predicted, actual) if not ok else actual
        factor = self._factor(action, edge_id)
        observed = max(1e-9, factor*actual/predicted)
        if not math.isfinite(observed):
            return
        self._update(self.actions, action or 'walk', observed, not ok)
        if edge_id is not None:
            self._update(self.corrections, str(edge_id), observed, not ok)
            stat = self.corrections[str(edge_id)]
            if not ok and stat['count'] >= 3:
                # 第三条失败样本激活单边模型时，也不能低于此前动作预算。
                stat['factor'] = max(stat['factor'], factor)

    def _update(self, table, key, observed, censored=False):
        previous = table.get(key, {'count': 0, 'factor': 1.})
        if censored:
            observed = max(observed, previous['factor'])
        table[key] = {'count': previous['count']+1,
                      'factor': (1-self.alpha)*previous['factor']+self.alpha*observed}

    def _load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if data['version'] != 1 or data['signature'] != self.signature:
                return
            actions, edges = data['actions'], data['edges']
            # 整份验证通过才使用缓存，损坏的半份数据不能污染预算。
            for table in (actions, edges):
                if not isinstance(table, dict):
                    return
                for key, stat in table.items():
                    if (not isinstance(key, str) or not isinstance(stat, dict)
                            or type(stat['count']) is not int or stat['count'] < 1
                            or not math.isfinite(stat['factor']) or stat['factor'] <= 0):
                        return
            if any(k not in {str(e) for e in self.edges} for k in edges):
                return
            self.actions, self.corrections = actions, edges
            self.cache_loaded = True
        except (OSError, ValueError, KeyError, TypeError):
            return

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {'version': 1, 'signature': self.signature,
                   'actions': self.actions, 'edges': self.corrections}
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', delete=False,
                                             dir=self.path.parent, prefix=self.path.name+'.',
                                             suffix='.tmp') as stream:
                tmp = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp is not None and tmp.exists():
                tmp.unlink()
