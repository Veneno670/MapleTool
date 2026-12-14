"""事件与运行状态的显示文字；保留事件源时间。"""
import math
from src.ui.contracts import UiEvent


def normalize_event(event, received_at):
    payload = dict(event)
    kind = str(payload.get("type", "unknown"))
    if kind == "lie_detector_resume":
        payload["message"] = ("已取消本次恢复" if payload.get('cancelled') else
                              "瞬时误触发，原巡逻继续" if payload.get('transient') and payload.get('ok') is True else
                              "已按原策略恢复战斗" if payload.get("ok") is True else "恢复失败：" + str(payload.get("error", "暂无原因")))
    elif kind == "lie_detector_confirm":
        n = payload.get("attempts", 1)
        payload["message"] = {"confirmed": f"已按 ESC 关闭测谎通过弹窗（{n} 次）",
                              "gone": "测谎通过弹窗已关闭",
                              "unconfirmed": f"测谎通过弹窗按 ESC {n} 次后仍未关闭，已停止巡逻并推送告警",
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


REASONS = {
    "user_stop": "已停止",
    "external_stop_or_focus_lost": "采集画面丢失超时或急停",
    "hp_below_threshold": "血量过低",
    "lie_detector_countdown": "测谎预告，已暂停",
    "lie_detector_active": "测谎中，已暂停",
    "lie_confirm_unconfirmed": "测谎通过弹窗未关闭，已紧急停止",
    "character_immobile_alert": "疑似阵亡飘墓碑或弹窗锁死，已紧急停止",
    "core_shutdown": "程序退出",
    "recovery_failed": "脱困失败，已停止",
    "game_disconnected": "游戏与服务器连接发生错误，已停止",
}


def stop_reason(reason):
    return REASONS.get(reason, reason or "待机中 · 等待连接采集画面")


def focus_pause_notice(combat):
    remaining = combat.get('focus_remaining_s')
    if remaining is None:
        return 'PC2 游戏客户区暂不可见，巡逻已暂停 · 等待画面恢复'
    seconds = math.ceil(max(0., remaining))
    return f'PC2 游戏客户区暂不可见，巡逻已暂停 · 剩余 {seconds} 秒，画面恢复即继续'


ANCHOR_STATES = {"hold": "站定", "recenter": "回站点", "patrol": "巡逻", "chase": "追怪", "flower": "吃花"}


def anchor_line(single):
    """单平台运行状态一行：定点 / 巡逻、当前状态、追怪次数，开了吃花时加上神圣祈祷剩余与吃到次数。"""
    state = ANCHOR_STATES.get(single.get("state"), str(single.get("state", "未知")))
    text = f"单平台：{state} · 追怪 {single.get('chase_count', 0)} 次"
    if single.get("anchor_on", single.get("anchor")):
        text += f" · 回站点 {single.get('recenter_count', 0)} 次"
    flower = single.get("flower_status")
    if isinstance(flower, dict) and flower.get("probing"):
        text += " · 队友不在，正在吃花位探一次"
    elif isinstance(flower, dict) and flower.get("inactive"):
        wait = flower.get("next_probe_s")
        text += " · 神圣祈祷未出现，暂停吃花" + (f"（{wait:.0f} 秒后去吃花位看一次）" if wait is not None else "")
    elif isinstance(flower, dict):
        remaining = flower.get("remaining_s")
        text += (f" · 神圣祈祷剩 {remaining:.0f} 秒" if remaining is not None else " · 神圣祈祷未读到")
        text += f" · 吃到 {flower.get('got', 0)} / 错过 {flower.get('missed', 0)}"
    return text
