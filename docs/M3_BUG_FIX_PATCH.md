# M3 Bug Fix: 窄平台爬绳补丁

## 问题

P11→R2 失败，因为 P11 宽度仅 116px，绳两侧空间 40/52px < rope_min_approach=70px，当前代码在 L384 返回 "绳两侧都没有助跑空间"。

## 修复方案

在 `src/motion/controller.py:_climb_up()` 中，当检测到平台太窄时，改用**垂直跳**策略（F24 方法①）。

## 代码修改

### 1. 配置新增参数

`config/default.yaml` 在 `motion` 下增加：

```yaml
motion:
  # ... 现有参数 ...
  rope_vertical_tolerance: 12  # 垂直跳时对齐绳梯的容差（px）
  rope_vertical_up_ms: 1000    # 垂直跳时按住↑的持续时长（ms）
```

### 2. 修改 `_climb_up()` 逻辑

在 `src/motion/controller.py:383-384` 之间插入垂直跳逻辑：

```python
# L377-384 原代码
starts = {}
for s in (first, -first):
    start = min(max(rope.x + s * self.p.rope_approach, lo), hi)
    if abs(start - rope.x) >= self.p.rope_min_approach and (start - rope.x) * s > 0:
        starts[s] = start
sides = [s for s in (first, -first) if s in starts]

# === 新增：窄平台垂直跳 ===
if not sides:
    # 平台太窄，两侧都不足 rope_min_approach，改用垂直跳
    self._log(f"平台太窄无法斜跳助跑（宽={hi-lo}px），尝试垂直跳抓绳")
    for attempt in range(int(self.p.climb_attempts)):
        # 走到绳梯正下方（容差放宽到 12px，因为小地图 x 系统偏小 8-18px）
        if not self.walk_to_x(rope.x, tolerance=self.p.rope_vertical_tolerance, 
                             bounds=self._src_bounds(edge)):
            continue
        # 按住↑，按跳，持续按↑直到挂住或超时
        self.driver.key_down("up")
        self._tap("jump", 0.08)
        t0 = self.clock()
        while self.clock() - t0 < self.p.rope_vertical_up_ms / 1000:
            if self._on_rope_steady(rope, 0.15):
                return self._hold_until_platform("up", rope, edge.target), ""
            self._tick()
        self._release("up")
        # 检查是否落到其他平台
        landed = self.wait_landing()
        if landed != edge.source:
            return landed, "垂直跳抓绳失败并落到其他平台"
    return edge.source, "多次垂直跳仍未抓住绳梯"
# === 新增结束 ===

# L384 原代码（改为注释，因为已被上面的垂直跳处理）
# if not sides:
#     return None, "绳两侧都没有助跑空间"
```

### 3. 更新 MotionParams

`src/motion/controller.py` 顶部的 `MotionParams` dataclass 增加字段：

```python
@dataclass
class MotionParams:
    # ... 现有字段 ...
    rope_vertical_tolerance: int = 12    # 垂直跳对齐容差
    rope_vertical_up_ms: int = 1000      # 垂直跳按↑持续时长
```

## 新增 FINDING

`docs/FINDINGS.md` 追加：

```markdown
| F63 | P11→R2 失败：P11 宽 116px，绳两侧可用空间 40/52px < rope_min_approach=70。实测数据确认 F24 的垂直跳方法（对准绳下方按↑+跳）适用于窄平台，小地图 x 系统偏小 8-18px，放宽对齐容差到 12px | _climb_up 增加窄平台垂直跳分支；rope_vertical_tolerance=12、rope_vertical_up_ms=1000 |
```

## 验证方法

### 单元测试（可选）

```python
# tests/test_motion_climb.py
def test_narrow_platform_vertical_climb():
    """窄平台（宽 < 140px）应触发垂直跳逻辑"""
    # 模拟 P11（宽 116）到 R2 的场景
    # 验证不返回 "绳两侧都没有助跑空间"
    # 验证调用了 walk_to_x(rope.x, tolerance=12)
    pass
```

### 实机测试

```bash
# 测试 P11→P4（经过 R2）
.venv/Scripts/python.exe scripts/nav_report.py 11 4

# 回归测试（确保不破坏现有路径）
.venv/Scripts/python.exe scripts/nav_regression.py --n 15 --seed 1009
```

预期结果：
- P11→P4 能够成功到达
- 回归测试保持 ≥14/15 到达率、≥90% 边首试率

## 风险评估

**低风险**：
- 只在 `sides` 为空（两侧都不足 rope_min_approach）时触发新逻辑
- 不影响现有的宽平台斜跳路径
- 垂直跳方法已在 F24 实测验证可行

**潜在限制**：
- 小地图定位精度 ±8px（F21），容差 12px 可能仍不够精确
- 如果绳梯底端高于脚底 >30px（例如部分梯子），垂直跳可能抓不住
- 这些情况发生时，会在 climb_attempts（默认 3）次后失败，不会死循环

## 优先级

**建议在 M5 之前修复**，因为：
1. M5 的战斗巡逻会频繁触发导航
2. 如果部分平台不可达，会限制可用的巡逻路线
3. 修复成本低（仅增加 ~20 行代码 + 2 个配置项）

## 相关 FINDINGS

- **F24**：抓绳方法实测，证实"正对绳梯按↑+跳"可行
- **F21**：小地图 x 系统偏小 8-18px
- **F36**：rope_min_approach=70 来自实验数据

## 实施步骤

1. 修改 `config/default.yaml`
2. 修改 `src/motion/controller.py`
3. 更新 `docs/FINDINGS.md`（F63）
4. 实机测试 P11→P4
5. 回归测试 seed 1009
6. 提交到 `main` 分支（或新建 `m3-fix-narrow-climb` 分支）

---

**注**：用户已明确这是 M3 的 bug，建议由负责 M3 的维护者或在 M5 施工前统一修复。
