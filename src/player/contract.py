"""人物识别模块的数据契约。

只使用标准库：``src.perception.observation`` 与 ``src.world.localizer`` 都要导入本文件，
不能让它连带导入 OpenCV 或项目内其他模块。所有数据类不可变，构造时校验不变量，非法值一律抛出
``ValueError``（失败关闭，不把缺失当成 0 或默认通过）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# 跟踪上下文：idle 会话未运行；paused 测谎/失焦；stationary 定点守点；patrol 其余运行状态；
# recovering 统一脱困接管中（此时人物识别按“人物在移动”处理）。
MODES = ('idle', 'paused', 'stationary', 'patrol', 'recovering')
DOT_KINDS = ('other', 'party')
IDENTITIES = ('unknown', 'acquiring', 'locked', 'ambiguous', 'lost')
EVIDENCE_LEVELS = ('strong', 'weak', 'none')
POSITIONS = ('visual', 'estimated', 'unusable')


def _pair(value, label: str, *, positive: bool = False) -> tuple[float, float]:
    """把二元坐标转成浮点元组；非实数、非有限数、要求正数时为非正都抛 ValueError。"""
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{label}必须是两个实数') from None
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError(f'{label}必须是有限数')
    if positive and not (x > 0 and y > 0):
        raise ValueError(f'{label}必须为正数')
    return (x, y)


def _optional_pair(value, label: str):
    return None if value is None else _pair(value, label)


def _optional_box(value, label: str):
    """(x, y, w, h) 框：只在存在时校验，宽高必须为正。"""
    if value is None:
        return None
    try:
        x, y, w, h = value
        box = tuple(float(v) for v in (x, y, w, h))
    except (TypeError, ValueError):
        raise ValueError(f'{label}必须是四个实数') from None
    if not all(math.isfinite(v) for v in box):
        raise ValueError(f'{label}必须是有限数')
    if box[2] <= 0 or box[3] <= 0:
        raise ValueError(f'{label}的宽高必须为正')
    return box


@dataclass(frozen=True)
class TrackingContext:
    """本帧所处的跟踪上下文；由 ``CombatLoop.tracking_context()`` 产生。"""

    mode: str
    session: int          # 会话代号；变化即视为新会话，识别状态必须清空
    anchor: tuple | None = None   # (platform_id, x, tolerance_px)，仅 mode=='stationary' 时非空

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f'未知的跟踪上下文模式: {self.mode!r}，必须是 {MODES} 之一')
        if not isinstance(self.session, int) or isinstance(self.session, bool):
            raise ValueError('跟踪上下文会话代号必须是整数')
        if self.session < 0:
            raise ValueError('跟踪上下文会话代号不能为负')
        if self.mode == 'stationary':
            if self.anchor is None:
                raise ValueError('定点上下文必须给出定点锚点 (platform_id, x, tolerance_px)')
            try:
                platform_id, x, tolerance = self.anchor
            except (TypeError, ValueError):
                raise ValueError('定点锚点必须是 (platform_id, x, tolerance_px)') from None
            if not isinstance(platform_id, int) or isinstance(platform_id, bool):
                raise ValueError('定点锚点里的平台编号必须是整数')
            if not math.isfinite(float(x)):
                raise ValueError('定点锚点里的 x 必须是有限数')
            if not math.isfinite(float(tolerance)) or float(tolerance) < 0:
                raise ValueError('定点锚点里的容差必须是非负有限数')
        elif self.anchor is not None:
            raise ValueError('只有定点上下文可以携带定点锚点')

    def brief(self) -> dict:
        return {'mode': self.mode, 'session': int(self.session),
                'anchor': None if self.anchor is None else [int(self.anchor[0]),
                                                            round(float(self.anchor[1]), 2),
                                                            round(float(self.anchor[2]), 2)]}


@dataclass(frozen=True)
class OtherDot:
    """小地图红/橙点位解算结果；由 ``OtherDotDetector`` 产出，挂在 ``Pose.others``。"""

    kind: str                       # 'other' 其他玩家（红）| 'party' 队友（橙）
    canvas: tuple                   # 完整小地图 canvas 坐标
    world_feet: tuple               # 世界坐标（已加 dot_feet_offset，脚底语义）
    confidence: float = 0.0         # 0~1
    confirmed: bool = False         # 连续帧确认
    ambiguous: bool = False         # 粘连、与黄点或另一点重叠、形状异常

    def __post_init__(self):
        if self.kind not in DOT_KINDS:
            raise ValueError(f'未知的小地图点位类型: {self.kind!r}，必须是 {DOT_KINDS} 之一')
        object.__setattr__(self, 'canvas', _pair(self.canvas, '点位 canvas 坐标'))
        object.__setattr__(self, 'world_feet', _pair(self.world_feet, '点位世界坐标'))
        try:
            confidence = float(self.confidence)
        except (TypeError, ValueError, OverflowError):
            raise ValueError('点位置信度必须是实数') from None
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError('点位置信度必须在 0~1 之间')
        object.__setattr__(self, 'confidence', confidence)
        for name in ('confirmed', 'ambiguous'):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f'点位 {name} 必须是布尔值')

    def brief(self) -> dict:
        return {'kind': self.kind,
                'canvas': [round(self.canvas[0], 2), round(self.canvas[1], 2)],
                'world_feet': [round(self.world_feet[0], 2), round(self.world_feet[1], 2)],
                'confidence': round(self.confidence, 3),
                'confirmed': self.confirmed, 'ambiguous': self.ambiguous}


@dataclass(frozen=True)
class OtherRegion:
    """他人屏幕排除区域（脚底屏幕坐标）；仅本模块内部与叠加画面使用。"""

    x: float
    y: float
    r: float
    kind: str
    trusted: bool

    def __post_init__(self):
        if self.kind not in DOT_KINDS:
            raise ValueError(f'未知的他人区域类型: {self.kind!r}，必须是 {DOT_KINDS} 之一')
        for name in ('x', 'y', 'r'):
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f'他人区域 {name} 必须是实数') from None
            if not math.isfinite(value):
                raise ValueError(f'他人区域 {name} 必须是有限数')
            object.__setattr__(self, name, value)
        if self.r <= 0:
            raise ValueError('他人区域半径必须为正')
        if not isinstance(self.trusted, bool):
            raise ValueError('他人区域 trusted 必须是布尔值')

    def brief(self) -> dict:
        return {'x': round(self.x, 2), 'y': round(self.y, 2), 'r': round(self.r, 2),
                'kind': self.kind, 'trusted': self.trusted}


@dataclass(frozen=True)
class SelfObservation:
    """本模块唯一对外输出：这一帧“是否看见自己 / 位置能否使用”的完整结论。

    ``identity`` 与 ``position`` 分开表达：身份是跟踪状态，位置是否可用只看当前位置依据是否成立。
    攻击许可不在本模块，下游只按 ``position in ('visual', 'estimated')`` 与 ``seen`` 判断。
    """

    ts: float
    frame_id: int
    identity: str
    seen: bool
    evidence: str
    position: str
    feet_screen: tuple | None = None
    feet_world: tuple | None = None
    error_screen: tuple | None = None     # 屏幕误差半宽 (ex, ey)
    nametag_box: tuple | None = None      # 仅 seen 时存在
    body_box: tuple | None = None         # 仅 seen 时存在
    others: tuple = ()                    # OtherRegion，供叠加画面
    last_seen_ts: float | None = None
    last_strong_ts: float | None = None
    reason: str = ''
    diag: dict = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, 'ts', _finite(self.ts, '时间戳'))
        if not isinstance(self.frame_id, int) or isinstance(self.frame_id, bool):
            raise ValueError('帧号必须是整数')
        if self.identity not in IDENTITIES:
            raise ValueError(f'未知的身份状态: {self.identity!r}，必须是 {IDENTITIES} 之一')
        if self.evidence not in EVIDENCE_LEVELS:
            raise ValueError(f'未知的证据等级: {self.evidence!r}，必须是 {EVIDENCE_LEVELS} 之一')
        if self.position not in POSITIONS:
            raise ValueError(f'未知的位置状态: {self.position!r}，必须是 {POSITIONS} 之一')
        if not isinstance(self.seen, bool):
            raise ValueError('seen 必须是布尔值')
        coordinates = (self.feet_screen, self.feet_world, self.error_screen)
        if self.position == 'unusable':
            if any(value is not None for value in coordinates):
                raise ValueError('位置不可用时脚底坐标与误差必须全部为 None')
        else:
            if any(value is None for value in coordinates):
                raise ValueError('位置可用时必须同时给出脚底屏幕坐标、世界坐标与误差')
            feet_screen = _pair(self.feet_screen, '脚底屏幕坐标')
            feet_world = _pair(self.feet_world, '脚底世界坐标')
            error = _pair(self.error_screen, '屏幕误差')
            if error[0] < 0 or error[1] < 0:
                raise ValueError('屏幕误差必须非负')
            object.__setattr__(self, 'feet_screen', feet_screen)
            object.__setattr__(self, 'feet_world', feet_world)
            object.__setattr__(self, 'error_screen', error)
        if self.position == 'visual' and not self.seen:
            raise ValueError('position=visual 必须同时 seen=True')
        if self.seen:
            if self.identity not in ('locked', 'ambiguous'):
                raise ValueError('接受视觉证据时身份必须是 locked 或 ambiguous')
            if self.evidence not in ('strong', 'weak'):
                raise ValueError('接受视觉证据时证据等级必须是 strong 或 weak')
        else:
            if self.evidence != 'none':
                raise ValueError('seen=False 时证据等级必须是 none')
        if self.identity in ('unknown', 'acquiring', 'lost') and self.position != 'unusable':
            raise ValueError('身份未建立或已失效时不得输出可用位置')
        for name in ('nametag_box', 'body_box'):
            value = _optional_box(getattr(self, name), name)
            if value is not None and not self.seen:
                raise ValueError(f'{name} 只在看见自己时才能给出')
            object.__setattr__(self, name, value)
        if not isinstance(self.others, tuple):
            raise ValueError('他人区域必须是元组')
        if any(not isinstance(region, OtherRegion) for region in self.others):
            raise ValueError('他人区域元组只能包含 OtherRegion')
        for name in ('last_seen_ts', 'last_strong_ts'):
            value = getattr(self, name)
            object.__setattr__(self, name, None if value is None else _finite(value, name))
        if not isinstance(self.reason, str):
            raise ValueError('reason 必须是字符串')
        if not isinstance(self.diag, dict):
            raise ValueError('diag 必须是字典')

    def brief(self) -> dict:
        return {
            'ts': round(self.ts, 2), 'frame_id': int(self.frame_id),
            'identity': self.identity, 'seen': self.seen, 'evidence': self.evidence,
            'position': self.position,
            'feet_screen': None if self.feet_screen is None else [round(v, 2) for v in self.feet_screen],
            'feet_world': None if self.feet_world is None else [round(v, 2) for v in self.feet_world],
            'error_screen': None if self.error_screen is None else [round(v, 2) for v in self.error_screen],
            'nametag_box': None if self.nametag_box is None else [round(v, 2) for v in self.nametag_box],
            'body_box': None if self.body_box is None else [round(v, 2) for v in self.body_box],
            'others': [region.brief() for region in self.others],
            'last_seen_ts': None if self.last_seen_ts is None else round(self.last_seen_ts, 2),
            'last_strong_ts': None if self.last_strong_ts is None else round(self.last_strong_ts, 2),
            'reason': self.reason, 'diag': dict(self.diag),
        }


def _finite(value, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{label}必须是实数') from None
    if not math.isfinite(number):
        raise ValueError(f'{label}必须是有限数')
    return number
