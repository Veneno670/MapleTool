"""画面朝向（11-28）：看见自己时，在脚点处分别用朝左、朝右两套头部样本打分，分高的一边就是人物朝向。

为什么要看画面：按键朝向（InputDriver.facing = 最后按下的左右键）在这些情况下会错——开工前不知道人物
朝哪边（默认按朝右）、双机时在 PC2 上手动按过方向键、施法后摇里点按方向键游戏没转身。以后要分朝向
出手的技能靠它决定要不要先转身；现在只记录、与按键朝向对比，不参与出手。

只用外貌线索（帽子/头部特征）的手截样本和它的镜像——名字、勋章行左右对称，看不出朝向；没截头部特征
就没有画面朝向。11-28 离线核对：林皇 11-16 素材 1364 帧读到名字，44% 给出判断，抽看 36 帧全对；
小萌新鸭停止截图 17 帧，11 帧判断全对，冰咆哮特效盖住人物的帧两边都只有 0.1~0.2 分、不判。
认得出时两边分差都在 0.3 以上，所以门槛定在最高分 ≥0.7、分差 ≥0.3。

不判断：本帧没看见自己、不在平台上（爬绳是背影）、超出画面、两边都认不出、分差太小；
cast_guard_s > 0 时按着攻击键和松开后这么久内也不判（默认 0：上面的素材里施法帧照样判得对）。
迟滞：同一边连续 confirm_votes 票（相邻两票间隔不超过 max_gap_s）才改判；票数不够时保持原判断。
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

SIDES = ('left', 'right')
DEFAULTS = {
    'enabled': True,
    'min_score': .7,         # 两边最高分低于此值：认不出（走路姿势、被特效或前景挡住）
    'margin': .3,            # 两边分差低于此值：分不清
    'search_px': 2,          # 脚点附近搜这么多像素（勋章行定位误差约 2px）
    'confirm_votes': 2,      # 同一边连续这么多票才改判
    'max_gap_s': .6,         # 相邻两票间隔超过此值，连票重新计
    'cast_guard_s': 0.,      # >0：按着攻击键及松开后这么久内不判
    'key_grace_s': .35,      # 方向键刚变过这么久内：画面还没跟上（采集 + 识别滞后），不算不一致
    'mismatch_log_s': .5,    # 画面与按键朝向不一致持续这么久，记一条日志
}


class FacingEstimator:
    def __init__(self, cue, cfg=None):
        """cue：外貌线索（AppearanceCue），没有时画面朝向不可用。"""
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.cue = cue
        self.enabled = bool(self.cfg['enabled']) and cue is not None
        # 累计统计（不随 reset 清零），健康日志每 5 秒带一次
        self.counters = dict.fromkeys(('votes', 'flips', 'agree', 'disagree', 'mismatches'), 0)
        self.reset()

    def reset(self):
        self.facing = None           # 画面确认的朝向
        self.confirmed_at = None     # 最近一张支持它的票的时间
        self._streak = (None, 0, None)    # (哪边, 连续几票, 上一票时间)
        self._last_attack = None
        self._key = self._key_changed_at = None
        self._mismatch_since = None
        self._mismatch_logged = False

    def update(self, gray, feet, timestamp, keys=(), grounded=False, key_facing=None) -> dict:
        """每帧调用一次；feet 为 None 表示本帧没看见自己。返回本帧诊断。"""
        if 'attack' in keys:
            self._last_attack = timestamp
        if key_facing in SIDES and key_facing != self._key:
            if self._mismatch_logged:
                log.info('[朝向] 方向键改为 %s，之前的不一致持续 %.1fs', key_facing, timestamp-self._mismatch_since)
            self._mismatch_since, self._mismatch_logged = None, False
            # 第一次看到的按键朝向不算转身：开工时 InputDriver 默认朝右，人物实际朝左就该记成不一致
            self._key_changed_at = None if self._key is None else timestamp
            self._key = key_facing
        vote, why, scores = None, None, None
        if not self.enabled:
            why = 'unavailable'
        elif feet is None:
            why = 'not_seen'
        elif not grounded:
            why = 'not_grounded'
        elif self._casting(timestamp):
            why = 'casting'
        else:
            scores = self.cue.side_scores(gray, feet, int(self.cfg['search_px']))
            vote, why = self._decide(scores)
        if vote is not None:
            self.counters['votes'] += 1
            self._accept(vote, timestamp)
        self._compare(timestamp)
        return {'facing': self.facing, 'vote': vote, 'why': why, 'key': self._key, 'fused': self.fused(),
                'confirmed_at': self.confirmed_at,
                'scores': None if scores is None else [None if scores[s] is None else round(scores[s], 3)
                                                       for s in SIDES]}

    def fused(self):
        """以后出手用的朝向：方向键刚变过（画面还没确认）信按键；否则以画面为准；画面还没判出来时用按键。"""
        if self.facing is None:
            return self._key
        if self._key is not None and self._key_changed_at is not None and (
                self.confirmed_at is None or self.confirmed_at < self._key_changed_at+float(self.cfg['key_grace_s'])):
            return self._key
        return self.facing

    def stats(self) -> dict:
        return {'enabled': self.enabled, 'facing': self.facing, 'key': self._key, **self.counters}

    def _casting(self, timestamp):
        guard = float(self.cfg['cast_guard_s'])
        return guard > 0 and self._last_attack is not None and 0 <= timestamp-self._last_attack < guard

    def _decide(self, scores):
        left, right = scores['left'], scores['right']
        if left is None or right is None:
            return None, 'edge'
        if max(left, right) < float(self.cfg['min_score']):
            return None, 'unclear'
        if abs(left-right) < float(self.cfg['margin']):
            return None, 'close'
        return ('left' if left > right else 'right'), 'vote'

    def _accept(self, vote, timestamp):
        side, count, last = self._streak
        continued = side == vote and last is not None and 0 <= timestamp-last <= float(self.cfg['max_gap_s'])
        count = count+1 if continued else 1
        self._streak = (vote, count, timestamp)
        if vote == self.facing:
            self.confirmed_at = timestamp
        elif count >= int(self.cfg['confirm_votes']):
            if self.facing is not None:
                self.counters['flips'] += 1
            self.facing, self.confirmed_at = vote, timestamp

    def _compare(self, timestamp):
        """画面确认的朝向晚于最近一次方向键变化（加滞后余量）时才和按键比；不一致持续够久记一条日志。"""
        if self.facing is None or self._key is None or self.confirmed_at is None:
            return
        if self._key_changed_at is not None and self.confirmed_at < self._key_changed_at+float(self.cfg['key_grace_s']):
            return
        if self.facing == self._key:
            self.counters['agree'] += 1
            if self._mismatch_logged:
                log.info('[朝向] 画面与按键恢复一致（%s），不一致持续 %.1fs',
                         self.facing, timestamp-self._mismatch_since)
            self._mismatch_since, self._mismatch_logged = None, False
            return
        self.counters['disagree'] += 1
        if self._mismatch_since is None:
            self._mismatch_since = timestamp
        if not self._mismatch_logged and timestamp-self._mismatch_since >= float(self.cfg['mismatch_log_s']):
            self._mismatch_logged = True
            self.counters['mismatches'] += 1
            log.info('[朝向] 画面朝向 %s 与按键朝向 %s 不一致已 %.1fs', self.facing, self._key,
                     timestamp-self._mismatch_since)
