# M4 Agent-1 工作总结（性能优化 + 分析脚本改进）

> 状态：历史阶段计划 / 实施与验证记录（2026-10-22 归档）。正文中的分支、授权、参数、待办与验收结论只对应当时基线，不代表当前任务或当前实机结果。当前依据见[文档索引](../../README.md)。
> 原位置：`docs/M4_AGENT1_SUMMARY.md`。历史正文保留，文件链接按新位置更新。

> 完成时间：2026-10-10
> 分支：`m4-perception`
> 前置：A7 第三轮失败（96/552有效样本，82.61%排除率）

## 完成的工作

### 1. OpenCL加速评估（结论：默认禁用）

**测试环境**：
- CPU: AMD 9800X3D（8核16线程）
- GPU: Intel Arc B580（12GB显存，OpenCL 3.0）
- 测试集: 60帧 1366×768 真实场景

**结果对比**：

| 模式 | p50 | p95 | max | >60ms |
|---|---:|---:|---:|---:|
| CPU only | 62.54ms | 70.29ms | 85.43ms | 48/60 |
| OpenCL (B580) | 64.40ms | 75.19ms | 90.80ms | 51/60 |
| **差异** | **+1.86ms** | **+4.9ms** | **+5.37ms** | **+3** |

**原因分析**：
1. **数据传输开销**：每帧CPU内存→GPU内存的传输时间超过计算收益
2. **模板尺寸小**：62×51模板在GPU上没有明显优势，CPU SIMD（AVX）已足够快
3. **调度延迟**：Intel Arc驱动的OpenCL调度有固定延迟

**结论**：
- 默认禁用OpenCL（`config/default.yaml: enable_opencl: false`）
- 保留开关供将来实验（例如更大模板或批量处理）
- 性能优化已通过算法改进（sparse_parts）达成：p50=44.23ms（线上实测）

### 2. 分析脚本改进（MP施法确认）

**问题**：
- 当前施法确认规则：**必须至少一只怪出现hit1/die1动作**
- 后果：所有「施法但未命中」的负样本被排除（**条件选择偏差**）
- 数据：63段有MP消耗证据，其中56段未通过旧规则，损失30个有效样本

**解决方案**：
- 集成 `a7_mp_audit.py` 的MP读取逻辑（识别HUD白色数字字形）
- 新增 `confirm_cast_mp()`：检查MP消耗38-42（技能40，容差±2）
- 修改 `audit['confirmed_cast']`：**MP确认 OR 受击判定**（而非AND）

**代码修改**：
```python
# scripts/analyze_skill_sweep.py 新增

def read_mp_value(image_path):
    """读取HUD中MP数值（复用a7_mp_audit.py的字形模板匹配）。"""
    # 734:741行，658:720列，识别白色数字
    # 返回 [当前MP, 最大MP] 或 None

def confirm_cast_mp(before_path, after_path, expected=40, tolerance=2):
    """通过MP消耗确认施法（0 < drop <= 42，最大MP不变）。"""
    # 返回 True/False/None（不可读）

# 在 analyze_cast() 中修改施法确认逻辑：
mp_confirmed = confirm_cast_mp(before_path, after_path)
hit_confirmed = (旧规则：至少一只怪受击)
audit['confirmed_cast'] = mp_confirmed or hit_confirmed
```

**预期效果**（待Agent-2采集后验证）：
- 补回30-50个样本（主要是边界外负样本）
- 改善四边±20px覆盖（当前仅4/1、2/0、3/1、1/1，需各≥3）

### 3. 文档更新

**新增**：
- `docs/archive/2026-10-stages/M4_A7_ACTIVE_PLAN.md`：第四轮主动巡逻采集计划（给Agent-2）
- `docs/archive/2026-10-stages/M4_AGENT1_SUMMARY.md`：本文档
- `docs/reports/FINDINGS.md` 新增 F63-F65

**修改**：
- `config/default.yaml`：新增 `enable_opencl: false` 注释
- `src/perception/mobs.py`：新增OpenCL初始化代码（可配置开关）
- `scripts/analyze_skill_sweep.py`：新增MP确认逻辑

## 测试验证

```bash
.venv/Scripts/python.exe -m pytest tests/ -q
# 结果：199 passed in 10.84s（无回归）
```

## 下一步（Agent-2）

Agent-2需要完成：
1. 实现 `scripts/exp_skill_boundary_active.py`（主动巡逻采集）
2. 修改 `scripts/analyze_skill_sweep.py`（位置基准改为δ=0，放宽齐全要求）
3. 实机采集300+有效样本（预计64分钟）
4. 验收A7（四边覆盖、≥90%一致率、人工抽查40例）

详见 `docs/archive/2026-10-stages/M4_A7_ACTIVE_PLAN.md`。

## 关键发现

**F63**：A7三轮失败根本原因是**刷怪机制**——固定刷怪点激活依赖全图怪物总数，原地等待不刷新。

**F64**：分析脚本过度保守，排除了大量有效负样本（未命中）和早死目标。

**F65**：OpenCL加速在当前硬件配置（小模板+高性能CPU）下反而降低性能。

## 提交记录

```
src/perception/mobs.py          # 新增OpenCL初始化（默认禁用）
scripts/analyze_skill_sweep.py # 新增MP施法确认
config/default.yaml             # 新增enable_opencl配置
docs/archive/2026-10-stages/M4_A7_ACTIVE_PLAN.md       # Agent-2完整计划
docs/archive/2026-10-stages/M4_AGENT1_SUMMARY.md       # 本总结
docs/reports/FINDINGS.md                # F63-F65
.runtime/m4-work/opencl-timing-test.json   # OpenCL测试数据
.runtime/m4-work/cpu-timing-test.json      # CPU基线数据
.runtime/m4-work/test_opencl_timing.py     # 性能测试脚本
.runtime/m4-work/test_cpu_timing.py        # 性能测试脚本
```

---

**验收状态**：
- ✅ Agent-1任务完成（OpenCL评估 + MP确认逻辑）
- ⏳ A7仍未达标（等待Agent-2采集+拟合）
- ✅ A5保持达标（90.25%召回，未改动）
- ✅ pytest 199通过（无回归）
