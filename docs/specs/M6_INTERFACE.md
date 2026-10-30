# M6 测谎模块接口说明（供主程序 UI 接入）

> **录像与本机提示音：** `anticheat.record_video` 默认 true；在 COUNTDOWN 或直接 ACTIVE 时开始、IDLE 时结束，同一轮只触发一次。视频由后台线程复用检测循环的最新游戏帧写成 30 FPS MJPEG AVI，保存在 `.runtime/recordings/lie-detector`；单段上限 600 秒或 512 MiB，不自动清理旧录像。`anticheat.alert_sound_enabled` 默认 false，`alert_sound_path` 在配置页选择本机 WAV/MP3/WMA。`anticheat.alert_sound_device` 为空时跟随系统默认，非空时使用配置页枚举的稳定输出设备 ID（十六进制）；设备缺失或断开时报错，不退回其它设备。指定设备播放使用独立事件循环的 Qt Multimedia 输出，不改变系统默认设备。提示音固定 10 秒，长音频只播从零开始的前 10 秒，短音频循环补足；退出工具会中断播放并关闭设备。设置保存后重启生效。
>
> 核心发出 `lie_detector_media` 事件，包含 `media_id`、`trigger_monotonic`、`result` 和视频/错误详情；result 为 recording_started/finished/error 或 sound_started/finished/error。按 trigger_monotonic 与测谎初始事件对应，即使视频在下一轮开始后才结束也挂回原记录。工具记录的 recording 字段保存 video_path、frames、fps、duration_s、reason、error；sound 独立保存提示音结果。媒体失败不影响原有测谎控制逻辑，文件选择和编码不在检测线程执行。

> **2026-10-14 宿主接入补充：** `ConsoleCore.cancel_auto_resume()` 已实现，返回 cancelled/pending_was；`status.anticheat.resume` 提供 pending、in_s、strategy 和 route。自动恢复准备使用取消令牌，不在路线准备期间持恢复状态锁，取消前后仍以战斗会话锁提交。`anticheat.enabled=false` 在启动时禁止启动检测线程；其他开关同样只在启动读取。`lie_detector` 事件带 wall_time/monotonic/transient，记录展示和导出使用北京时间。公开取消及手动停止取消待恢复时会发送 cancelled 恢复事件。算法、F7 含义和最终游戏通过/失败未知的限制保持。真实五页入口及持久记录见 [M7_LIVE.md](../guides/M7_LIVE.md)，尚未执行新宿主的游戏实机验收。

日期：2026-10-12。分支：`m6`（ab88ad3 检测/暂停/恢复，192c60d 自动通关，162fd38 控制台显示）。
算法：用户 identity-v6d（liedetect_0930），移植与改动见 `src/anticheat/README.md`。

本文只描述**已实现**的对外接口。标「待做」的是 UI 接入时建议补的接口，目前没有代码。

## 1. 模块结构与线程

| 位置 | 作用 |
|---|---|
| `src/anticheat/tracker/` | 用户算法原包（状态机 + 跟踪器）。UI 不直接调用 |
| `src/anticheat/detector.py` `LieDetectorMonitor` | 状态机的线程安全包装；按状态节流；派发事件与目标坐标 |
| `src/anticheat/detector.py` `AntiCheatLoop` | 独立线程 `AntiCheatLoop`，从 `CaptureManager` 取最新帧，每轮调用 `on_tick` |
| `src/anticheat/mouse.py` `MouseFollower` | 小游戏中把光标移到目标；F7 中断本轮 |
| `src/core.py` `ConsoleCore` | 组装以上对象，处理事件：停止战斗、开关鼠标跟随、到时自动恢复战斗 |

`ConsoleCore` 上的实例属性：`core.lie_detector`（LieDetectorMonitor）、`core.anticheat`（AntiCheatLoop）、`core.mouse`（MouseFollower）。
`core.start()` / `core.shutdown()` 已负责启动和停止检测线程，UI 无需另行管理。

**线程注意：** 事件回调、鼠标移动、自动恢复都在 `AntiCheatLoop` 线程中执行。UI 收到事件后必须转到界面线程再更新控件（现有 `EventRelay` 的 Qt 信号即为此用）。

## 2. 状态机

| 状态 | 含义 | 战斗 | 鼠标 |
|---|---|---|---|
| `IDLE` | 待机，5Hz 检测 | 不干预 | 不动 |
| `COUNTDOWN` | 出现“N秒后，测谎小游戏开始”预告弹窗 | 立即停止 | 不动 |
| `ACTIVE` | 石盘小游戏进行中，最高 60Hz 跟踪 | 保持停止 | 跟随目标（需允许控制 + 游戏前台） |
| `COOLDOWN` | 小游戏刚结束，约 1 秒防抖 | 保持停止 | 已释放 |

正常顺序：`IDLE → COUNTDOWN → ACTIVE → COOLDOWN → IDLE`。
没识别到预告时也可能 `IDLE → ACTIVE`；预告后小游戏没出现，2.5 秒后会 `COUNTDOWN → IDLE`。

## 3. 读取状态

### 3.1 `core.status()["anticheat"]`（桥接 `GET /status` 同一字段）

```json
{
  "state": "ACTIVE",
  "active": true,
  "sessions": 1,
  "message": "Tracking active | Pos: (680, 369)",
  "dialog_bbox": null,
  "arena_roi": [307, 115, 751, 501],
  "target": [680.3, 369.3],
  "last_event": {"from": "COUNTDOWN", "to": "ACTIVE", "t": 1234.567},
  "error": "",
  "mouse": {
    "active": true, "interrupted": false, "moves": 214,
    "last_screen": [1240, 612], "interrupt_key": "F7", "error": ""
  }
}
```

（数值取自 F162 实机帧回放；COUNTDOWN 时同一帧给出 `"dialog_bbox": [469, 167, 428, 404]`，`arena_roi`/`target` 为 null。）

| 字段 | 说明 |
|---|---|
| `state` | 第 2 节四种状态之一 |
| `active` | `COUNTDOWN` 或 `ACTIVE` 时为 true，UI 可用于高亮警告 |
| `sessions` | 本次启动以来识别到的小游戏轮数 |
| `message` | 状态机最近一条英文描述，适合放在调试信息里 |
| `dialog_bbox` | 预告弹窗框 `[x, y, w, h]`，客户区像素，仅 COUNTDOWN 时有值 |
| `arena_roi` | 石盘区域 `[x, y, w, h]`，客户区像素，仅 ACTIVE 时有值；1366×768 下实测约 `(307,115,751,501)` |
| `target` | 当前跟踪的图形中心 `[x, y]`，客户区像素；没有可靠目标时为 null |
| `last_event.t` | `time.perf_counter()` 时间戳，只用于比较先后，不是墙钟时间 |
| `error` | 检测线程最近一次异常；正常为空字符串 |
| `mouse.active` | 本轮鼠标跟随是否开启（ACTIVE 期间为 true） |
| `mouse.interrupted` | 本轮是否已被 F7、急停或关闭允许控制中断；下一轮自动重置 |
| `mouse.moves` | 本轮实际移动光标的次数（坐标没变化时不重复移动） |
| `mouse.last_screen` | 最近一次光标的屏幕坐标 |

UI 绘制叠加层时，`dialog_bbox` / `arena_roi` / `target` 都与捕获帧（即客户区）像素一致，可直接画在预览图上。

### 3.2 战斗侧（`GET /combat/status`）

被测谎停止时，`stop_reason` 为 `lie_detector_countdown` 或 `lie_detector_active`，`state` 为 `stopped`（不是 `emergency`）。自动恢复后 `running` 回到 true。

没有预告、小游戏画面直接出现（IDLE→ACTIVE）时，默认先**暂停**而不是停止（`pause_until_confirmed`）：`state` 为 `paused`，`running` 仍为 true，当前动作被取消、按键全部松开、不派发新动作，事件文件记 `session_pause`。状态机离开 ACTIVE 时：

- 不足最短会话帧数（`Trigger aborted (transient pulse of N frames)`，几帧的误触发）：原会话继续，路线进度、圈数、统计和事件文件都不变，记 `session_resume`（含 `paused_s`）。
- 真实小游戏结束：按原逻辑以 `lie_detector_active` 停止，回到待机后按原 strategy/route 重启。

## 4. 事件（`core.add_sink` 订阅）

所有事件都带 `ts`（`HH:MM:SS.mmm` 墙钟时间）和 `type`。

### 4.1 `lie_detector`：状态切换，每次切换一条

```json
{"ts": "12:00:01.234", "type": "lie_detector", "from": "IDLE", "state": "COUNTDOWN",
 "message": "Lie Detector dialog detected! 3s countdown..."}
```

### 4.2 `lie_detector_resume`：自动恢复战斗的结果

```json
{"ts": "12:00:20.100", "type": "lie_detector_resume", "ok": true, "strategy": "sweep"}
{"ts": "12:00:50.100", "type": "lie_detector_resume", "ok": false, "error": "需允许控制、游戏前台及有效 M3 导航"}
```

`strategy` 为被打断时的策略；为 null 表示当时使用默认策略。失败事件只在重试超时（`resume_timeout_s`）后发出一次。

瞬时误触发后原会话继续时发 `{"type": "lie_detector_resume", "ok": true, "transient": true}`（没有重启，所以不带 strategy）。

### 4.3 相关的已有事件

- `stop`：急停（控制台按钮、关闭允许控制、桥接 `/stop`），同时会取消待恢复并中断鼠标跟随。
- `allow`：允许控制开关变化。

当前控制台的显示格式见 `src/ui/main_window.py::_fmt_event`。

## 5. 控制入口（已实现）

| 操作 | 调用 | 对测谎的影响 |
|---|---|---|
| 急停 | `core.emergency_stop(reason)` / 桥接 `POST /stop` | 取消待恢复；中断本轮鼠标跟随 |
| 关闭允许控制 | `core.set_allowed(False)` | 同急停；且允许控制关闭期间鼠标不会移动 |
| 手动启动战斗 | `core.start_combat(approved=True, strategy=...)` / `POST /combat/start` | 取消待恢复（以用户这次启动为准） |
| 手动停止战斗 | `core.stop_combat()` / `POST /combat/stop` | 取消待恢复 |
| 中断本轮鼠标 | 游戏中按 F7（`interrupt_key`），或代码调用 `core.mouse.interrupt(reason)` | 只停鼠标，不停检测，不影响之后的自动恢复 |
| 重置状态机 | `core.lie_detector.reset()` | 回到 IDLE；用于调试，正常不需要 |

自动恢复规则：只有**被测谎停止的那次战斗**会被恢复；回到 IDLE 后等待 `resume_delay_s` 再启动；未就绪（失焦、上一个动作未退出等）时每秒重试，直到 `resume_timeout_s`。

## 6. 配置（`config/default.yaml` → `anticheat:`）

| 键 | 默认 | 说明 |
|---|---|---|
| `idle_fps` | 5 | 待机检测频率；1366×768 每次约 5.5ms |
| `active_fps` | 60 | 预告/小游戏期间的上限频率，实际受捕获帧率限制 |
| `dialog_sentinel` | true | 是否检测预告弹窗 |
| `stop_combat` | true | 预告或小游戏出现时停止战斗 |
| `pause_until_confirmed` | true | 无预告直接出现小游戏时先暂停，几帧误触发则原会话继续；false 为立即停止（旧行为） |
| `auto_solve` | true | 小游戏中鼠标自动跟随 |
| `interrupt_key` | F7 | 中断本轮鼠标跟随的键（支持 F1–F12、ESC、PAUSE） |
| `auto_resume` | true | 结束后自动恢复战斗 |
| `resume_delay_s` | 2.0 | 回到待机后的等待时间 |
| `resume_timeout_s` | 30.0 | 自动恢复的重试时限 |

**配置只在启动时读取**，`auto_solve` 甚至决定是否挂接鼠标回调；修改后需重启控制台。

## 7. UI 接入时建议补的接口（待做）

以下目前**没有代码**，按主程序 UI 的需要再定：

1. **运行时开关**：`auto_solve` / `auto_resume` / `stop_combat` 的读写方法，以及对应的桥接接口，让 UI 勾选框不用重启即可生效。实现时把 `on_track` 改为始终挂接、在 `MouseFollower.follow` 内判断开关即可。
2. **取消本次自动恢复**：单独的“这次测谎后不要自动继续”按钮，可直接包装现有的 `core._cancel_lie_detector_resume()` 为公开方法，并显示待恢复倒计时（`_resume_at`、`_resume_strategy`、`_resume_pending` 目前是私有字段）。
3. **待恢复状态字段**：在 `status()["anticheat"]` 中增加 `resume: {pending, strategy, in_s}`，供 UI 显示“X 秒后恢复战斗”。
4. **叠加层**：用第 3.1 节的 `dialog_bbox` / `arena_roi` / `target` 在预览图上画框和目标点。
5. **提醒**：COUNTDOWN 时播放提示音或闪烁窗口；`lie_detector_resume.ok=false` 时提醒用户手动处理。
6. **小游戏记录**：每轮的开始/结束时间、鼠标移动次数、是否被中断；若能识别游戏的通过/失败提示，可一并记录（目前不识别结果）。
7. **全局急停热键**（如用户需要）：目前 F7 只中断鼠标跟随，整个程序的急停仍是控制台按钮。

## 8. 验证现状

- 离线：用户 47 段实录全部识别预告；44 段完整录像均识别小游戏开始与结束（开始与记录相差 ≤0.07s，结束相差 ≤0.4s）；13038 帧历史战斗画面零误报。录像中旧方案控制的游戏光标与本方案目标距离中位 14.2px（一致性，不是通过率）。证据在 `.runtime/m6/`。
- 实机：**尚未验证**。自动通关是否被游戏判定通过、结束后自动恢复是否成功，需真实测谎时确认。
