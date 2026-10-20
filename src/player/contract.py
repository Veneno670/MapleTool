"""人物识别的数据契约（06A §3）。

只依赖标准库：``src/perception/observation.py`` 与 ``src/world/localizer.py`` 都要导入本文件，
这里一旦导入项目模块就会形成循环导入。所有数据类不可变，构造时校验不变量，违反即抛 ``ValueError``。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

CONTEXT_MODES = ('idle', 'paused', 'stationary', 'patrol', 'recovering')
IDENTITIES = ('unknown', 'acquiring', 'locked', 'ambiguous', 'lost')
EVIDENCE_LEVELS = ('strong', 'weak', 'none')
POSITIONS = ('visual', 'estimated', 'unusable')
DOT_KINDS = ('other', 'party')


def finite(*values) -> bool:
    """全部是有限实数（bool 不算数）。"""
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
               for v in values)


def _pair(value, name: str, *, nonnegative=False) -> tuple[float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 2 or not finite(*value):
        raise ValueError(f'{name} 必须是两个有限实数')
    if nonnegative and min(value) < 0:
        raise ValueError(f'{name} 不能为负')
    return float(value[0]), float(value[1])


def _box(value, name: str):
    if value is None:
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 4 or not finite(*value):
        raise ValueError(f'{name} 必须是 (x, y, w, h) 四个有限实数')
    if value[2] < 0 or value[3] < 0:
        raise ValueError(f'{name} 的宽高不能为负')
    return tuple(float(v) for v in value)


def _rounded(value, digits=2):
    if value is None:
        return None
    if isinstance(value, (tuple, list)):
        return [_rounded(v, digits) for v in value]
    return round(float(value), digits)


class ConfigReader:
    """按段读取并校验配置：缺键、非数、NaN、越界都抛带键名的中文 ``ValueError``。

    人物识别（``perception.self_tracking``）与红橙点（``minimap.others``）共用；只用标准库，
    所以能放在契约文件里。
    """

    def __init__(self, section, prefix: str):
        if not isinstance(section, dict):
            raise ValueError(f'缺少配置段 {prefix}')
        self.section, self.prefix = section, prefix

    def _raw(self, key):
        if key not in self.section:
            raise ValueError(f'缺少配置项 {self.prefix}.{key}')
        return self.section[key]

    def number(self, key, *, lo=None, hi=None, positive=False) -> float:
        raw = self._raw(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f'配置项 {self.prefix}.{key} 必须是实数')
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError(f'配置项 {self.prefix}.{key} 必须是有限数')
        if positive and value <= 0:
            raise ValueError(f'配置项 {self.prefix}.{key} 必须大于 0')
        if lo is not None and value < lo:
            raise ValueError(f'配置项 {self.prefix}.{key} 不能小于 {lo}')
        if hi is not None and value > hi:
            raise ValueError(f'配置项 {self.prefix}.{key} 不能大于 {hi}')
        return value

    def integer(self, key, *, lo=None, hi=None) -> int:
        value = self.number(key, lo=lo, hi=hi)
        if value != int(value):
            raise ValueError(f'配置项 {self.prefix}.{key} 必须是整数')
        return int(value)

    def flag(self, key) -> bool:
        raw = self._raw(key)
        if not isinstance(raw, bool):
            raise ValueError(f'配置项 {self.prefix}.{key} 必须是 true/false')
        return raw

    def pair(self, key, *, positive=False) -> tuple[float, float]:
        raw = self._raw(key)
        if (not isinstance(raw, (list, tuple)) or len(raw) != 2
                or any(isinstance(v, bool) for v in raw) or not finite(*raw)):
            raise ValueError(f'配置项 {self.prefix}.{key} 必须是两个有限实数')
        if positive and min(raw) <= 0:
            raise ValueError(f'配置项 {self.prefix}.{key} 必须大于 0')
        return float(raw[0]), float(raw[1])

    def raw(self, key):
        return self._raw(key)


@dataclass(frozen=True)
class TrackingContext:
    """本帧跟踪上下文，由 ``CombatLoop.tracking_context()`` 产生（总纲 §5.1）。"""
    mode: str
    session: int
    anchor: tuple | None = None       # (platform_id, x, tolerance_px)，仅 stationary

    def __post_init__(self):
        if self.mode not in CONTEXT_MODES:
            raise ValueError(f'未知跟踪模式：{self.mode!r}')
        if isinstance(self.session, bool) or not isinstance(self.session, int):
            raise ValueError('会话代号必须是整数')
        if self.anchor is not None:
            if self.mode != 'stationary':
                raise ValueError('只有定点模式才带定点锚点')
            if (not isinstance(self.anchor, tuple) or len(self.anchor) != 3
                    or not finite(*self.anchor[1:]) or self.anchor[2] < 0):
                raise ValueError('定点锚点必须是 (平台, x, 容差)')

    def brief(self) -> dict:
        return {'mode': self.mode, 'session': self.session,
                'anchor': None if self.anchor is None else list(self.anchor)}


@dataclass(frozen=True)
class OtherDot:
    """小地图上其他玩家（红）或队友（橙）的点位，挂在 ``Pose.others``（06A §3.2）。"""
    kind: str
    canvas: tuple[float, float]
    world_feet: tuple[float, float]
    confidence: float
    confirmed: bool
    ambiguous: bool

    def __post_init__(self):
        if self.kind not in DOT_KINDS:
            raise ValueError(f'未知点位类型：{self.kind!r}')
        object.__setattr__(self, 'canvas', _pair(self.canvas, '点位 canvas 坐标'))
        object.__setattr__(self, 'world_feet', _pair(self.world_feet, '点位世界坐标'))
        if not finite(self.confidence) or not 0 <= self.confidence <= 1:
            raise ValueError('点位置信度必须在 0~1')
        if not isinstance(self.confirmed, bool) or not isinstance(self.ambiguous, bool):
            raise ValueError('confirmed / ambiguous 必须是布尔值')

    def brief(self) -> dict:
        return {'kind': self.kind, 'canvas': _rounded(self.canvas),
                'world_feet': _rounded(self.world_feet, 1),
                'confidence': round(self.confidence, 3),
                'confirmed': self.confirmed, 'ambiguous': self.ambiguous}


@dataclass(frozen=True)
class OtherRegion:
    """他人点位在主画面上的脚底排除区域（06A §3.3、§8.2）。"""
    x: float
    y: float
    r: float
    kind: str
    trusted: bool

    def __post_init__(self):
        if not finite(self.x, self.y, self.r) or self.r <= 0:
            raise ValueError('他人区域必须是有限坐标与正半径')
        if self.kind not in DOT_KINDS:
            raise ValueError(f'未知点位类型：{self.kind!r}')
        if not isinstance(self.trusted, bool):
            raise ValueError('trusted 必须是布尔值')

    def contains(self, point) -> bool:
        return math.dist((self.x, self.y), point) < self.r

    def brief(self) -> dict:
        return {'x': round(self.x, 2), 'y': round(self.y, 2), 'r': round(self.r, 2),
                'kind': self.kind, 'trusted': self.trusted}


@dataclass(frozen=True)
class SelfObservation:
    """人物识别模块唯一的对外输出（06A §3.4）。

    三件事分开表达：``seen``（本帧是否直接看见自己）、``position``（位置能否用于投影）、
    ``identity``（身份状态）。是否攻击不在这里决定。
    """
    ts: float
    frame_id: int
    identity: str
    seen: bool
    evidence: str
    position: str
    feet_screen: tuple[float, float] | None = None
    feet_world: tuple[float, float] | None = None
    error_screen: tuple[float, float] | None = None
    nametag_box: tuple | None = None
    body_box: tuple | None = None
    others: tuple = ()
    last_seen_ts: float | None = None
    last_strong_ts: float | None = None
    reason: str = ''
    diag: dict = field(default_factory=dict)

    def __post_init__(self):
        if not finite(self.ts):
            raise ValueError('观测时间必须是有限数')
        if isinstance(self.frame_id, bool) or not isinstance(self.frame_id, int):
            raise ValueError('frame_id 必须是整数')
        if self.identity not in IDENTITIES:
            raise ValueError(f'未知身份状态：{self.identity!r}')
        if self.evidence not in EVIDENCE_LEVELS:
            raise ValueError(f'未知证据等级：{self.evidence!r}')
        if self.position not in POSITIONS:
            raise ValueError(f'未知位置来源：{self.position!r}')
        if not isinstance(self.seen, bool):
            raise ValueError('seen 必须是布尔值')
        coords = (self.feet_screen, self.feet_world, self.error_screen)
        # 不变量 1/2：不可用 ⇔ 三者全空；可用时都必须有限、误差非负
        if self.position == 'unusable':
            if any(v is not None for v in coords):
                raise ValueError('位置不可用时坐标与误差必须为空')
        else:
            object.__setattr__(self, 'feet_screen', _pair(self.feet_screen, '屏幕脚底'))
            object.__setattr__(self, 'feet_world', _pair(self.feet_world, '世界脚底'))
            object.__setattr__(self, 'error_screen',
                               _pair(self.error_screen, '屏幕误差', nonnegative=True))
        # 不变量 3：直接视觉位置必须本帧看见
        if self.position == 'visual' and not self.seen:
            raise ValueError('visual 位置要求本帧看见自己')
        # 不变量 4：seen 与证据等级、身份状态一致
        if self.seen:
            if self.identity not in ('locked', 'ambiguous'):
                raise ValueError('只有锁定/歧义身份才能看见自己')
            if self.evidence == 'none':
                raise ValueError('看见自己时必须有证据等级')
        elif self.evidence != 'none':
            raise ValueError('没看见自己时证据等级必须为 none')
        # 不变量 5：身份未建立时没有位置
        if self.identity in ('unknown', 'acquiring', 'lost') and self.position != 'unusable':
            raise ValueError('身份未建立时位置必须不可用')
        # 不变量 6：框只在看见时存在
        if not self.seen and (self.nametag_box is not None or self.body_box is not None):
            raise ValueError('没看见自己时不能输出名牌/身体框')
        object.__setattr__(self, 'nametag_box', _box(self.nametag_box, '名牌框'))
        object.__setattr__(self, 'body_box', _box(self.body_box, '身体框'))
        if not isinstance(self.others, tuple) or not all(isinstance(r, OtherRegion) for r in self.others):
            raise ValueError('others 必须是 OtherRegion 元组')
        for name in ('last_seen_ts', 'last_strong_ts'):
            value = getattr(self, name)
            if value is not None and not finite(value):
                raise ValueError(f'{name} 必须是有限数')
        if not isinstance(self.reason, str) or not isinstance(self.diag, dict):
            raise ValueError('reason 必须是字符串，diag 必须是字典')

    @property
    def usable(self) -> bool:
        return self.position != 'unusable'

    def brief(self) -> dict:
        return {'ts': self.ts, 'frame_id': self.frame_id, 'identity': self.identity,
                'seen': self.seen, 'evidence': self.evidence, 'position': self.position,
                'feet_screen': _rounded(self.feet_screen), 'feet_world': _rounded(self.feet_world),
                'error_screen': _rounded(self.error_screen),
                'nametag_box': _rounded(self.nametag_box), 'body_box': _rounded(self.body_box),
                'others': [r.brief() for r in self.others],
                'last_seen_ts': self.last_seen_ts, 'last_strong_ts': self.last_strong_ts,
                'reason': self.reason, 'diag': self.diag}
