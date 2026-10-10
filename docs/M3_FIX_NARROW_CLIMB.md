# M3 窄窗口爬绳修复计划

> **2026-10-11 更新**：用户本轮指定的新策略覆盖下文旧版“窄平台直接垂直起跳”的方案。常规使用 85px/250ms，空间不足时允许至少 70px；两侧安全起点均不足 70px 时，依次采用 200/150/120ms，每档默认 3 次，耗尽后才垂直起跳。此次独立修复分支为 `codex/narrow-rope-timing`，不合并或推送 main，也不改动 `m5-combat`。旧方案及其旧分支约定保留为历史记录；本轮以文末更新记录为准。

> 由 Claude 验收后下发。在新分支 `m3-fix-narrow-climb` 上开发（从 `main` 分支出）。
> **约束**：只改 `src/motion/` 中爬绳相关代码和 `config/default.yaml` 的 motion 配置；不改 `src/perception/`、`src/topology/`。
> 每个新发现按格式追加 `docs/FINDINGS.md`，从 **F63** 起编号。

## 0. 问题描述

**现象**：在窄平台（宽度 < `rope_approach` 85px）上执行 `climb_up` 时，无法完成斜跳抓绳动作。

**根本原因**（用户确认）：
- 当前配置 `rope_approach: 85`（F36 实测：距绳 ≥70px 才能稳定抓住，50px 失败 4/4、60px 成功 2/4、70px+ 成功 12/12）
- 代码在平台宽度不足时会将助跑距离钳制到平台内，但**没有设置下限**
- 窄平台（如宽度仅 50px）会导致助跑距离被钳到 50px 以下，根据 F36 数据这个距离抓绳成功率接近 0%
- 当前有 `rope_min_approach: 70` 配置项但**未被实际使用**

**影响范围**：所有宽度 < 85px 的平台上的爬绳动作。

## 1. 修复目标

在窄平台上执行 `climb_up` 时：
1. **如果平台宽度 ≥ `rope_min_approach`（70px）**：使用钳制后的助跑距离（平台允许的最大值）
2. **如果平台宽度 < `rope_min_approach`（70px）**：**放弃斜跳抓绳**，改用**正对绳下方垂直跳+抓绳**的备用方案

## 2. 实施步骤

### 2.1 诊断与数据收集（离线）

1. 在 `.runtime/` 中查找或创建窄平台爬绳失败的录像/日志（如果现有导航回归日志中有相关失败案例，优先使用）
2. 确认失败时的平台宽度、实际助跑距离、绳索位置
3. 记录到 FINDINGS（F63+）

### 2.2 代码修改（离线）

**文件**：`src/motion/rope_climb.py`（或爬绳逻辑所在文件）

**修改点 1**：在计算助跑起点时，增加 `rope_min_approach` 下限判断

当前逻辑（推测）：
```python
# 当前：只钳制到平台内
start_x = clamp(rope_x - rope_approach * direction, platform_left, platform_right)
actual_approach = abs(rope_x - start_x)
```

修改后：
```python
# 计算理想助跑起点
ideal_start_x = rope_x - rope_approach * direction
# 钳制到平台内
clamped_start_x = clamp(ideal_start_x, platform_left, platform_right)
actual_approach = abs(rope_x - clamped_start_x)

# 检查是否满足最小助跑距离
if actual_approach < rope_min_approach:
    # 平台太窄，无法斜跳抓绳 → 使用备用方案
    return _climb_vertical_grab(...)
else:
    # 正常斜跳流程
    start_x = clamped_start_x
    ...
```

**修改点 2**：实现垂直抓绳备用方案 `_climb_vertical_grab`

F24 记录：「正对绳梯下方按住↑+跳」可以抓绳，但「站立只按↑抓不住 R14（底端高于脚 24px）」

备用方案逻辑：
```python
def _climb_vertical_grab(rope_x, rope_bottom_y, platform, driver, config):
    """窄平台备用方案：正对绳下方垂直跳抓绳"""
    # 1. 走到绳正下方（x 对齐，容差 rope_align_tolerance=6）
    target_x = rope_x
    walk_to(target_x, tolerance=config.rope_align_tolerance)
    
    # 2. 确认站稳
    wait_still(config.still_ms)
    
    # 3. 按住 ↑+跳，持续到绳底上方
    #    根据 F24，跳跃高度 ≈75px，滞空 ≈0.58s
    #    如果绳底高于脚 > 75px，这个方法会失败
    if rope_bottom_y - current_pose.feet_y > 75:
        logger.warning(f"绳底过高 ({rope_bottom_y - current_pose.feet_y}px)，垂直抓绳可能失败")
    
    driver.key_down('up')
    driver.tap_key('jump')  # ALT
    time.sleep(0.3)  # 跳跃上升阶段
    driver.key_up('up')
    
    # 4. 检查是否成功抓住（y 坐标开始上升 = 正在爬绳）
    #    爬速 100.7 px/s (F24)
    time.sleep(0.2)
    if is_climbing():  # 通过 y 坐标变化判断
        return True
    else:
        return False  # 失败，由调用方重试或报错
```

**注意事项**：
- 垂直抓绳对 x 对齐要求较高（`rope_align_tolerance: 6`），但窄平台上微调空间有限
- 如果绳底过高（> 75px 跳跃高度），垂直抓绳会失败 → 在这种情况下应该在拓扑构图阶段就标记为不可达
- 保持最多 3 次重试逻辑（`climb_attempts: 3`）

### 2.3 配置更新

确认 `config/default.yaml` 中已有：
```yaml
motion:
  rope_approach: 85          # 斜跳抓绳：助跑起点距绳 x（F36 实验：≥70px 12/12）
  rope_min_approach: 70      # 平台空间不足时允许的最小助跑距离（F36）
  rope_align_tolerance: 6    # 垂直抓绳：x 对齐容差
```

如果需要新增配置项（如垂直抓绳的高度限制），添加并注释：
```yaml
  rope_vertical_max_height: 75  # 垂直抓绳的最大高度差（跳跃高度，F4）
```

### 2.4 测试（离线 + 实机）

**离线单元测试**（`tests/test_motion.py`）：
1. 模拟窄平台（宽度 50px、65px、75px、90px）+ 绳索在中央
2. 验证：
   - 宽度 90px（≥ 85）：使用斜跳，助跑距离 = 85
   - 宽度 75px（≥ 70）：使用斜跳，助跑距离 = 75（钳制值）
   - 宽度 65px（< 70）：切换到垂直抓绳
   - 宽度 50px（< 70）：切换到垂直抓绳
3. 检查绳底过高场景的警告日志

**实机回归测试**：
```bash
.venv/Scripts/python.exe scripts/nav_regression.py --n 15 --seed 1009
```
- 验收线：到达 ≥ 14/15、边首试 ≥ 90%（M3 最终基线 15/15、93%）
- 重点关注之前 `climb_up` 相关的失败案例是否改善

### 2.5 边缘情况处理

**场景 1**：绳索不在平台中央，而是贴近一侧端点
- 检查助跑方向选择逻辑：优先选择空间更大的一侧
- 如果两侧都 < `rope_min_approach`，使用垂直抓绳

**场景 2**：绳底高度超过跳跃高度（> 75px）
- 当前代码逻辑（F36）：会尝试 3 次，每次换另一侧
- 修改后：如果检测到绳底过高且平台过窄，应该直接失败并记录，而不是浪费 3 次重试
- 建议在拓扑构图时就排除这种不可达的绳索连接

**场景 3**：垂直抓绳失败
- 保持当前的重试逻辑（最多 3 次）
- 如果 3 次都失败，返回 `False`，由上层导航重新规划或报错

## 3. 验收标准

| # | 项目 | 标准 | 验证方式 |
|---|---|---|---|
| 1 | 代码修改 | 在助跑距离计算中正确应用 `rope_min_approach` 下限；实现垂直抓绳备用方案 | 代码审查 |
| 2 | 配置完整 | `config/default.yaml` 中所有相关配置项有中文注释，注明数据来源（F36/F24/F4） | 检查配置文件 |
| 3 | 单元测试 | 新增窄平台场景测试 ≥ 4 个，覆盖临界宽度（70px 上下）；全部 pytest 通过 | 运行 pytest |
| 4 | 导航回归 | seed1009 回归：到达 ≥ 14/15、边首试 ≥ 90% | 实机运行 |
| 5 | 不回归其他 | VisionLoop ≈ 21Hz；感知测试全部通过 | 实机运行 + pytest |
| 6 | 文档 | FINDINGS 从 F63 起有新记录；修改说明写入本文件末尾 | 阅读 |

## 4. 交付方式

- 提交到 `m3-fix-narrow-climb` 分支，**不要**合并或推送 `main`
- 完成后告知用户「M3 窄窗口爬绳修复完成，分支 `m3-fix-narrow-climb`」
- 附上：
  - 提交列表
  - 导航回归结果（到达率、边首试率）
  - 新增的 FINDINGS 条目（F63+）
  - 是否达标的自评

## 5. 验收方将检查的点

Claude 会：
- 代码审查：确认 `rope_min_approach` 真正生效，垂直抓绳逻辑合理
- 复跑单元测试：确认窄平台场景覆盖
- 复跑导航回归：seed1009，期望 ≥14/15、≥90%
- 检查 `src/perception/`、`src/topology/` 未被改动
- 确认全部 pytest 通过

## 附录：相关 FINDINGS 摘要

| # | 发现 | 处理 |
|---|---|---|
| F24 | 抓绳方法：①正对绳梯下方按住↑+跳；②左右移动中按住↑+跳斜跳穿过绳 x。站立只按↑抓不住 R14（底端高于脚 24px）。小地图精度 ±8 无法保证①的对准；②从绳左 ≈60px 助跑 0.25s 后斜跳一次成功 | climb_up 改为斜跳抓绳（助跑 60px/250ms，失败换另一侧，最多 3 次）|
| F36 | 斜跳抓绳实验（R14 右侧，助跑 250ms）：距绳 50px 0/4、60px 2/4、70/85/100px 各 4/4 | rope_approach 60→85；平台空间不足时钳到平台内，但不小于 rope_min_approach=70 |
| F38 | seed1009 回归：到达 15/15，边首试 95/102（93%）| M3 导航达到可用水平；剩余个例留待后续 |

---

## 修改记录（由执行 Agent 填写）

### 2026-10-11：极窄平台分档缩短助跑间隔

- `src/motion/controller.py`：两侧任一可用起点距离 ≥70px，保留常规 250ms/最多 3 次；两侧均不足时，先从空间更大的一侧出发，失败时交替尝试另一侧。按 200ms ×3 →150ms ×3 →120ms ×3 →垂直 ×3 执行，每次先重新站到安全起点并停稳。成功立即退出；落到其他平台、定位丢失或急停立即退出当前动作，不在错误位置继续下一档。无安全斜跳起点时直接垂直。
- 极窄平台的起跳后横向持续时间最多 500ms，但在预测位置到达平台安全区边缘时提前松方向，继续保持上键尝试抓绳。原有 20px 边距和定位提前量保持原值。固定 500ms 横移在窄平台模拟中会掉出另一端，该保护使后续重试可执行；常规平台仍保留原来的固定横移时间。
- 垂直兜底每次重试都重新对准绳下方并停稳，避免上次碰撞/落地漂移累积。
- `config/default.yaml`：更新 motion 注释，85/70/250ms、80ms 跳键、500ms 最大横移和 `climb_attempts=3` 原配置值不变。200/150/120ms 是用户本轮指定的固定档位。
- `tests/test_rope_timing.py`：新增 16 项测试，覆盖各档成功立即停止、9 次斜跳耗尽后的 3 次垂直、85/70px 常规临界值、绳靠边但另一侧空间足够、无安全起点、掉到其他平台、急停释放按键及助跑中急停不再发跳键、走位离开平台，以及 P11 的 116px/32–44px/30px 绳底间隙几何运动模拟。原窄平台模拟测试同步改为验证失败后仍可继续重试。
- `src/perception/`、`src/topology/` 和 M5 战斗源码未修改。

离线验证：完整 `pytest -q` **239 项通过（10.86 秒）**；`git diff --check` 通过。包含新增 16 项抓绳测试及原有 M3/M4 测试。本分支未包含尚未验收的 M5 战斗实现，不能把本轮测试总数写成 M5 的 300 项回归。

实机证据：旧垂直方案 P11→R2→P4 的一次导航包含 4 次失败边执行，共 12 次垂直起跳，未到达 P4（`.runtime/m3-narrow/20261011-022228`）。随后 P21→R13 共 26 次 200/250ms 实验，规范化 65px 目标组分别 5/5 与 3/5、55px 目标组均 0/3；目标距离与实际停位不同，不能据此降低全局 70px 下限，也不能推断 R2 已修复。完整记录在 `.runtime/rope-timing-200ms/REPORT.md`。

本轮新策略的 **P11→R2→P4 实机测试及 seed1009 回归待重启后执行**。离线测试/简化物理成功不作为实机达标结论。用户需重新启动当前仓库的 `run_console.cmd`，勾选“允许控制”并保持游戏前台，使控制台加载已修改的源码。
