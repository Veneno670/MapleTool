"""保留事件源时间；滚动战斗事件与 sink 分开处理。"""
from collections import Counter
import json
import math
from m7.contracts import UiEvent


def normalize_event(event, received_at):
    payload = dict(event)
    kind = str(payload.get("type", "unknown"))
    if kind == "lie_detector_resume":
        payload["message"] = ("已取消本次恢复" if payload.get('cancelled') else
                              "瞬时误触发，原巡逻继续" if payload.get('transient') and payload.get('ok') is True else
                              "已按原策略恢复战斗" if payload.get("ok") is True else "恢复失败：" + str(payload.get("error", "暂无原因")))
    elif kind == "lie_detector_confirm":
        payload["message"] = {"confirmed": f"已点击测谎通过弹窗的确认（{payload.get('clicks')} 次）",
                              "gone": "测谎通过弹窗已关闭",
                              "unconfirmed": f"测谎通过弹窗点击 {payload.get('clicks')} 次后仍未关闭，请手动点击确认",
                              "timeout": "小游戏结束后未出现通过弹窗"}.get(payload.get("result"), "测谎通过弹窗")
    elif kind == 'lie_detector_media':
        payload['message']={'recording_started':'测谎录像已开始',
                            'recording_finished':'测谎录像已保存',
                            'recording_error':'测谎录像失败',
                            'sound_started':'测谎提示音开始播放（10 秒）',
                            'sound_finished':'测谎提示音播放结束',
                            'sound_error':'测谎提示音播放失败'}.get(payload.get('result'),'测谎录像/提示音')
        if payload.get('error'):payload['message']+='：'+str(payload['error'])
    elif kind == "map_changed":
        payload["message"] = (f"切换到地图 {payload.get('map_id')} 失败：{payload['error']}" if payload.get("error")
                              else f"识别到当前地图 {payload.get('map_id')}，已从 {payload.get('previous')} 切换")
    else:
        payload.setdefault("message", payload.get("message") or payload.get("reason") or payload.get("state") or kind)
    timestamp=payload.get('wall_time')
    return UiEvent(timestamp if type(timestamp) in (float,int) and math.isfinite(timestamp) else received_at, kind, payload)


class CombatEvents:
    def __init__(self):
        self.session = None
        self.previous = Counter()

    def consume(self, combat, received_at):
        session = combat.get("event_log", combat.get("session_id"))
        if session != self.session:
            self.session, self.previous = session, Counter()
        current, result = Counter(), []
        events = combat.get("events") or []
        if not isinstance(events, list):
            return []
        for event in events[-20:]:
            if not isinstance(event,dict): continue
            key = json.dumps(event,sort_keys=True,ensure_ascii=False)
            current[key] += 1
            if current[key] > self.previous[key]:
                result.append(normalize_event(dict(event, source="combat"), received_at))
        self.previous = current
        return result


REASONS = {"user_stop":"已停止", "external_stop_or_focus_lost":"游戏失焦超时或急停", "perception_timeout":"画面或定位丢失", "hp_below_threshold":"血量过低", "possible_stuck":"可能卡住", "sweep_navigation_failed":"路线导航失败", "sweep_no_path":"路线走不通", "lie_detector_countdown":"测谎预告，已暂停", "lie_detector_active":"测谎中，已暂停", "core_shutdown":"程序退出", "patrol_return_failed":"掉落后无法返回所选平台"}


def stop_reason(reason):
    if reason and reason.startswith("rope_recovery_"): return "挂绳脱困失败："+reason
    return REASONS.get(reason,reason or "模拟数据正常 · 未连接游戏")
