# M3 Bug 报告：窄平台爬绳失败

## 问题描述

在地图 103010000 中，从 P11 跳上绳梯 R2 时失败，因为 P11 平台太窄，无法容纳当前的助跑距离。

## 实测数据

**P11 平台**：
- 宽度：116px
- 范围：[-1873, -1757]

**R2 绳梯**：
- 位置：x = -1821

**空间计算**：
- 绳到左端：52px
- 绳到右端：64px
- 扣除 edge_margin=12 后：
  - 可用左侧：40px
  - 可用右侧：52px

**当前参数（F36）**：
- `rope_approach = 85`（首选助跑距离）
- `rope_min_approach = 70`（最小助跑距离）

**结论**：两侧都不足 70px，当前代码会钳制到平台边界内（40/52px），导致助跑距离严重不足，斜跳抓不住绳。

## 根本原因

`src/motion/actions.py:_climb_up()` 的逻辑：
```python
# L227-231
actual_approach = max(rope_min_approach, min(rope_approach, available_space))
if actual_approach < rope_min_approach:
    actual_approach = max(rope_min_approach, available_space)
```

当 `available_space < rope_min_approach` 时，实际助跑距离会被降到 40/52px，但代码**没有后备方案**：
1. 不会切换到"正对绳梯正下方按↑+跳"的策略（F24 证实这种方法可行）
2. 不会尝试另一侧（当前会尝试，但两侧都不足 70px 后仍然失败）

## 历史背景

**F24**（2026-10-09 M3 物理标定）：
> 抓绳方法（用户确认 + 实测）：①正对绳梯下方按住↑+跳；②左右移动中按住↑+跳斜跳穿过绳 x。站立只按↑抓不住 R14（底端高于脚 24px）。小地图精度 ±8 无法保证①的对准；②从绳左 ≈60px 助跑 0.25s 后斜跳一次成功，空中在绳 x 处被吸附。

**F36**（2026-10-09 M3 导航复测）：
> climb_up 最弱：历次 R14 斜跳中从读数 185（距绳 51）起跑 24 次仅 2 次抓住。对照实验（scripts/exp_rope_grab.py，R14 右侧，助跑 250ms）：距绳 50px 0/4、60px 2/4、70/85/100px 各 4/4
> → rope_approach 60→85；平台空间不足时钳到平台内，但不小于 rope_min_approach=70

当时增加了 `rope_min_approach=70` 作为下限，但**没有考虑平台本身宽度 < 140px（两侧各 70）的情况**。

## 修复方案

### 方案 A：正对绳梯垂直跳（推荐）

当平台两侧空间都 < `rope_min_approach` 时，改用 F24 的方法①：
1. 走到绳梯正下方（x 坐标对齐，容差 ±4px，F21 小地图 x 系统偏小 8-18px）
2. 按住↑，按跳（不需要←/→），持续按↑直到挂住

**优点**：
- F24 已证实可行（"①正对绳梯下方按住↑+跳"）
- 不需要助跑空间
- 适用于任意窄平台

**缺点**：
- 小地图定位精度 ±8px（F21），需要放宽对齐容差到 ±12px
- 如果绳梯底端高于脚底 > 某阈值（例如 R14 是 24px），可能抓不住

**实现**：
```python
# 在 _climb_up 中增加判断
if max(left_space, right_space) < rope_min_approach:
    # 垂直跳抓绳
    log("Platform too narrow for approach run, using vertical jump")
    # 走到绳 x ±12px
    # 按住↑ + 跳，持续↑ 1.0s
```

### 方案 B：缩短助跑距离 + 增加重试（备选）

接受助跑不足，但增加重试次数和容错：
1. 当 `available_space < rope_min_approach` 时，用 `available_space - 8`（留 8px 余量）
2. 重试次数从 3 次增加到 5 次
3. 每次重试微调起跑点 ±8px

**优点**：
- 保持斜跳逻辑不变

**缺点**：
- F36 数据显示 50px 助跑成功率 0/4，60px 成功率 2/4，40px 预计更低
- 增加重试会延长单次导航时间

### 方案 C：预先标记窄平台 + 规避（不推荐）

在拓扑图构建时，标记宽度 < 140px 的平台，爬绳边不通过这些平台：
```python
if platform_width < 140:
    # 不生成从该平台到上层的 climb_up 边
```

**优点**：
- 根本避免问题

**缺点**：
- 会使部分合法路径不可达（例如 P11→P4 可能是唯一路径）
- 不符合实际游戏操作（玩家确实可以从 P11 爬上 R2）

## 推荐修复

**采用方案 A**，在 `src/motion/actions.py:_climb_up()` 中增加窄平台判断：

1. 计算左右可用空间（扣除 edge_margin）
2. 如果 `max(left_space, right_space) < rope_min_approach`：
   - 改用垂直跳：走到绳 x ±12px，按住↑+跳，持续↑ 1.0s
3. 否则保持现有斜跳逻辑

**新增配置项**：
```yaml
motion:
  rope_vertical_tolerance: 12  # 垂直跳时对齐容差（px）
  rope_vertical_hold_ms: 1000  # 垂直跳时按↑持续时长（ms）
```

**新增 FINDING**：
```markdown
| F63 | P11→R2 失败：P11 宽 116，绳两侧空间 40/52 < rope_min_approach=70。当前斜跳抓不住。F24 证实正对绳梯按↑+跳可行（小地图定位 ±8），但未实现 | motion 增加窄平台判断，改用垂直跳 |
```

## 验证方法

1. **单元测试**：合成窄平台场景（宽 60-120px），验证触发垂直跳逻辑
2. **实机测试**：`scripts/nav_report.py 11 4`，验证 P11→P4 能否成功
3. **回归测试**：`scripts/nav_regression.py --n 15 --seed 1009`，验证不破坏已通过路径

## 相关代码位置

- `src/motion/actions.py:_climb_up()` L220-270
- `config/default.yaml` motion 配置
- `docs/FINDINGS.md` F24/F36

## 优先级

**High**：这是 M3 导航回归的已知失败路径，会导致部分目标不可达。

## 责任归属

- **发现者**：用户实机测试
- **修复责任**：M3 motion 模块维护者（或 M5 施工前修复）
- **验收责任**：Claude（重跑回归测试）
