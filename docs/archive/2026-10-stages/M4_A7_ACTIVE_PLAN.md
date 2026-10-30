# M4 · A7 雷电术判定框标定（第四轮，主动巡逻走位）

> 状态：历史阶段计划 / 实施与验证记录（2026-10-22 归档）。正文中的分支、授权、参数、待办与验收结论只对应当时基线，不代表当前任务或当前实机结果。当前依据见[文档索引](../../README.md)。
> 原位置：`docs/M4_A7_ACTIVE_PLAN.md`。历史正文保留，文件链接按新位置更新。

> 在 `m4-perception` 分支继续。完成并经 Claude 验收后才合并 main。
> 约束沿用 `docs/archive/2026-10-stages/M4_PLAN.md`：不改 `src/motion`、`src/topology`；感知模块内不得有按键；门限进配置；FINDINGS 续编号。

## 0. 为什么要换方法（第四次）

前三轮失败原因：
- **第一轮（手动走位）**：怪物持续移动，走位完成时相对偏移已改变；雷电术一击即杀，每只怪只产生一个样本。
- **第二轮（边界试探）**：同样的怪物移动问题，且需要精确走位（±6px），样本产生率极低。
- **第三轮（被动原地采样）**：刷怪机制问题——**固定刷怪点的激活依赖全图怪物总数**，原地等待不会刷新。连续施法清空附近怪物后，206段录像完全无怪（82.61%排除率），只得到96个有效样本（需要300）。

**新方法：主动巡逻全图现有怪物，精确控制相对位置。** 不等怪物刷新，而是：
1. 用感知系统扫描全图可见怪物
2. 为每只怪物生成8-16个预设相对位置（覆盖四边和四个斜角、边界内外）
3. 逐个导航到目标位置 → 施法 → 录像 → 立即离开
4. 循环直到采集到300+有效样本

**优势**：
- 利用全图现有怪物，不依赖刷新机制
- 主动控制相对位置，保证边界覆盖（每条边±20px内各≥3命中、≥3未命中）
- 用录像首帧位置作为标注基准，怪物移动不影响（施法瞬间相对位置是准确的）
- 施法后立即离开，避免被碰撞推离

**解决的问题**：
- ✅ 刷怪机制限制（不等刷新，用现有怪物）
- ✅ 样本产生率低（预期从18%提升到40%+）
- ✅ 边界覆盖不足（主动生成边界位置）
- ✅ 怪物移动误差（用施法瞬间位置，不是受击时刻）

## 1. 关键事实（已验证，直接使用）

- 屏幕到世界的比例 k = 1.0（F39）。**同一帧内**，怪物相对脚底的屏幕偏移就等于世界偏移。
- `PlayerDetector` 给出脚底屏幕坐标（站立时误差约 2.5px）；`MobDetector` 召回 90.25%、精确 97.33%（A5已达标）。
- 每种怪都有 `hit1`、`die1` 模板。**受击 = 施法后一段时间内，动作变成 hit1 或 die1，或伤害数字出现在它头上。**
- 雷电术 `mobCount: 6`：一次最多命中 6 只；观测施法间隔约 870ms。
- M3 导航已验证可用：15/15 到达、93% 首试成功率。

## 2. 步骤

### 2.1 采集脚本（新建 `scripts/exp_skill_boundary_active.py`）

**输入参数**：
```bash
python scripts/exp_skill_boundary_active.py \
    --target-samples 320 \
    --positions config/a7_boundary_positions.json \
    --interval-s 0.3 \
    --max-nav-time 15 \
    --output .runtime/datasets/m4/skill-sweep/a7-active-round4
```

**采集流程**（单次循环）：

1. **获取当前所有可见怪物**：
   ```python
   snapshot = bridge.get('/perception')
   candidates = [m for m in snapshot['mobs'] 
                 if m['fresh'] and not m['action'].startswith('die')]
   ```

2. **为每只怪物生成候选位置**：
   ```python
   # 从配置读取预设相对偏移（世界坐标）
   positions = load_positions_config()  # 见下文配置示例
   
   tasks = []
   for mob in candidates:
       mob_world_x = mob['world']['x']
       mob_world_y = mob['world']['y']
       
       for preset in positions:
           dx, dy = preset['offset']
           target_x = mob_world_x + dx
           target_y = mob_world_y + dy
           
           # 检查目标位置是否可达（在平台上且可行走）
           platform = find_platform_at(target_x, target_y)
           if platform and is_platform_walkable(platform):
               tasks.append({
                   'mob_id': mob['mob_id'],
                   'mob_track_id': mob['track_id'],
                   'mob_world': (mob_world_x, mob_world_y),
                   'target_pose': (target_x, target_y, platform['id']),
                   'relative_offset': (dx, dy),
                   'preset_label': preset['label']
               })
   ```

3. **按距离排序，逐个执行**：
   ```python
   # 按当前位置到目标的距离排序（优先近处）
   current_pose = bridge.get('/pose')
   tasks.sort(key=lambda t: abs(t['target_pose'][0] - current_pose['x']) + 
                             abs(t['target_pose'][1] - current_pose['feet_y']))
   
   # 每轮最多执行50次，避免超时
   for task in tasks[:50]:
       # 导航到目标位置
       success = motion.navigate_to_pose(
           x=task['target_pose'][0],
           feet_y=task['target_pose'][1],
           platform_id=task['target_pose'][2],
           tolerance=8  # ±8px容差
       )
       
       if not success:
           failures.append({**task, 'reason': 'nav_failed'})
           continue
       
       # 等待站定（100ms内位移<2px）
       if not wait_still(max_ms=500, threshold_px=2):
           failures.append({**task, 'reason': 'not_still'})
           continue
       
       # 开始录像（ROI以角色为中心）
       current = bridge.get('/pose')
       roi = compute_roi(current['screen_x'], current['screen_y'], 
                        width=700, height=400)
       
       recording_id = bridge.post('/experiment', {
           'keys': ['A'],  # 攻击键
           'pre_ms': 300,
           'post_ms': 1000,
           'roi': roi,
           'save_before_after_hud': True  # 保存完整HUD用于MP读取
       })
       
       # 保存元数据
       manifest['casts'].append({
           'cast_id': recording_id,
           'task': task,
           'timestamp': time.time()
       })
       
       # 等待录像完成（300+1000+缓冲 = 1.5s）
       time.sleep(1.5)
       
       # 立即离开，不等击杀结果（避免碰撞推离）
       # 下一次循环会重新扫描怪物
   ```

4. **每50次施法后，离线分析并统计**：
   ```python
   if len(manifest['casts']) % 50 == 0:
       # 调用分析脚本
       result = subprocess.run([
           sys.executable, 'scripts/analyze_skill_sweep.py',
           '--dataset', output_dir,
           '--out', output_dir / 'analysis',
           '--quick'  # 快速模式：只统计有效样本数，不生成完整报告
       ], capture_output=True)
       
       summary = json.loads(result.stdout)
       valid_count = summary['valid_samples']
       
       print(f"已采集 {len(manifest['casts'])} 次施法")
       print(f"有效样本: {valid_count}/{target_samples}")
       print(f"四边覆盖: {summary['edge_coverage']}")
       
       # 如果某条边样本不足，下一轮优先采集该边方向
       adjust_priority(summary['edge_coverage'])
   ```

5. **停止条件**：
   - 有效样本数 ≥ 320（含10%余量）
   - 四边±20px内，命中/未命中各≥3
   - 连续5轮无新增有效样本（可能怪物已全部清空）

**预设位置配置** (`config/a7_boundary_positions.json`)：
```json
{
  "positions": [
    {"label": "left_in", "offset": [-160, 0], "expected": "hit"},
    {"label": "left_edge", "offset": [-170, 0], "expected": "boundary"},
    {"label": "left_out", "offset": [-180, 0], "expected": "miss"},
    {"label": "right_in", "offset": [160, 0], "expected": "hit"},
    {"label": "right_edge", "offset": [170, 0], "expected": "boundary"},
    {"label": "right_out", "offset": [180, 0], "expected": "miss"},
    {"label": "top_in", "offset": [0, -60], "expected": "hit"},
    {"label": "top_edge", "offset": [0, -70], "expected": "boundary"},
    {"label": "top_out", "offset": [0, -80], "expected": "miss"},
    {"label": "bottom_in", "offset": [0, 60], "expected": "hit"},
    {"label": "bottom_edge", "offset": [0, 66], "expected": "boundary"},
    {"label": "bottom_out", "offset": [0, 76], "expected": "miss"},
    {"label": "top_left", "offset": [-120, -40], "expected": "hit"},
    {"label": "top_right", "offset": [120, -40], "expected": "hit"},
    {"label": "bottom_left", "offset": [-120, 40], "expected": "hit"},
    {"label": "bottom_right", "offset": [120, 40], "expected": "hit"}
  ],
  "note": "offset为相对怪物脚底的世界坐标偏移；expected仅用于诊断，不影响标注"
}
```

### 2.2 分析脚本修改（`scripts/analyze_skill_sweep.py`，已完成）

**已完成的修改**（由Agent-1完成）：
1. **MP施法确认**：集成 `a7_mp_audit.py` 的逻辑，通过HUD的MP数值变化（消耗38-42）确认施法
2. **逻辑修改**：`audit['confirmed_cast'] = mp_confirmed or hit_confirmed`
3. **好处**：保留「全未命中」的负样本，消除条件选择偏差

**仍需修改**（本轮新增）：
1. **位置基准**：用按键前最后一帧的怪物位置（不是δ=0~500ms的受击时刻）
2. **简化δ要求**：只用δ=0，不要求所有δ齐全（避免早死目标被排除）
3. **标注优先级**：优先使用MP确认，其次用受击判定

**修改代码**（待Agent-2实现）：
```python
# 在 analyze_cast() 函数中：

# 1. 位置基准改为按键前最后一帧
cast_frame_index = ref  # 已经是按键前最后一帧
mob_bbox_at_cast = detection['bbox']  # 施法瞬间位置

# 2. δ只用于判断受击，不用于位置
# 删除或注释掉 "delta_position_missing" 的排除条件
# if len(positions) != len(cfg['delta_ms']):
#     reasons.append('delta_position_missing')

# 修改为：只保存δ=0的位置（施法瞬间）
positions = {'0': [x-same_feet[0], y-same_feet[1], w, h]}
position_frames = {'0': {'file': frames[ref]['file'], 't': frames[ref]['t'],
                        'bbox': detection['bbox'], 'feet': same_feet}}

# 3. 受击判定：扫描按键后0~1000ms的所有帧
hit = None
for i in post:
    if track.get(i) and track[i]['action'] in HIT_ACTIONS:
        hit = True
        evidence_index = i
        break
if hit is None and longest_missing(...) < cfg['missing_frames']:
    hit = False  # 持续可见但无受击动作
```

### 2.3 预期采集时间与资源

**假设**：
- 全图平均 15 只可见怪物
- 每只怪 16 个预设位置，过滤后保留 8 个可达
- 每次任务：导航3s + 施法1.5s + 缓冲0.5s = 5s
- 有效样本率 40%（远高于被动采样的18%）

**计算**：
- 需要施法次数：320 / 0.4 = 800 次
- 每轮 50 次施法 = 50 × 5s = 4 分钟
- 共 16 轮 = **64 分钟采集时间**

**优化**：
- 可以跳过导航失败的任务（不浪费时间）
- 采集到200个样本后先分析，有针对性地补采边界
- 如果某条边已达标，下一轮跳过该方向的位置

### 2.4 验收线（与M4_A7_PLAN.md相同）

| # | 项目 | 标准 |
|---|---|---|
| 1 | 样本量 | 拟合用的有效样本 ≥ 300，来自 ≥ 100 次施法、≥ 3 个区域 |
| 2 | 四边覆盖 | 在拟合出的每条边 ±20px 内，「受击」和「未受击」样本**各 ≥ 3 个** |
| 3 | 一致率 | 测试集一致率 ≥ 90% |
| 4 | 标注质量 | 人工抽查 40 个样本，自动标注准确率 ≥ 95% |
| 5 | 选目标时刻 | δ曲线（本轮简化为只用δ=0） |
| 6 | 对称性 | 左右边差值，以及是否按对称处理 |
| 7 | 采样 | 每次施法的保存帧率；< 20fps 的施法不计入或单独说明 |
| 8 | 不回归 | 全量 pytest 通过；不改动 A5 已通过的检测配置 |

全部达标后才能把 `config/default.yaml` 中 `skills.thunderbolt` 的 `range` 改成拟合值，`calibrated: true`。

## 3. 实施检查清单

### Phase 1: 代码实现（预计5小时）

- [ ] 新建 `scripts/exp_skill_boundary_active.py`
- [ ] 实现怪物扫描与候选位置生成
- [ ] 实现导航循环与录像保存
- [ ] 实现每50次的离线分析统计
- [ ] 新建 `config/a7_boundary_positions.json`
- [ ] 修改 `scripts/analyze_skill_sweep.py`：
  - [ ] 位置基准改为施法瞬间（δ=0）
  - [ ] 删除"所有δ齐全"的要求
  - [ ] 简化受击判定逻辑
- [ ] 单元测试：
  - [ ] 候选位置过滤（只保留可达平台）
  - [ ] 导航失败重试逻辑
  - [ ] MP确认 + 受击判定的组合

### Phase 2: 实机采集（预计75分钟，需要用户）

**准备**：
- [ ] 用户启动游戏（管理员权限）
- [ ] 用户启动 `run_console.cmd`，勾选「允许控制」
- [ ] 游戏窗口保持前台
- [ ] 角色在 103010000 地图（已有M3导航数据）

**执行**：
```bash
.venv/Scripts/python.exe scripts/exp_skill_boundary_active.py \
    --target-samples 320 \
    --output .runtime/datasets/m4/skill-sweep/a7-active-round4
```

**监控**：
- [ ] 每50次打印统计（有效样本数、四边覆盖）
- [ ] 记录导航失败次数（连续5次失败应停止）
- [ ] 记录游戏失焦次数（自动停止）

### Phase 3: 离线分析（预计30分钟）

```bash
.venv/Scripts/python.exe scripts/analyze_skill_sweep.py \
    --dataset .runtime/datasets/m4/skill-sweep/a7-active-round4 \
    --out .runtime/m4-work/a7-active-round4 \
    --finalize --verify
```

**检查输出**：
- [ ] `summary.json`：有效样本数、施法数、四边覆盖
- [ ] `samples.json`：每个样本的位置、受击状态、排除原因
- [ ] `casts.json`：每次施法的MP确认、受击目标数
- [ ] `review.json`：40例盲审（20/20）
- [ ] `pytest.txt`：全量测试通过

### Phase 4: 验收（预计1小时）

- [ ] **A7.1 样本量**：≥300有效样本（来自≥100施法、≥3区域）
- [ ] **A7.2 四边覆盖**：每边±20px内命中/未命中各≥3
- [ ] **A7.3 一致率**：测试集≥90%
- [ ] **A7.4 人工抽查**：40例、≥95%准确率
- [ ] **A7.5 不回归**：pytest通过、A5配置不变
- [ ] **A7.6 四边数值**：给出拟合的left/right/top/bottom
- [ ] **A7.7 对称性**：左右边差值≤6px → `needs_facing: false`

### Phase 5: 更新配置与文档（预计30分钟）

- [ ] 更新 `config/default.yaml`：
  ```yaml
  skills:
    thunderbolt:
      range:
        lt: [-170, -70]  # 拟合值
        rb: [170, 66]    # 拟合值
      origin_offset: [0, 0]
      needs_facing: false
      calibrated: true  # 只有全部验收通过才改true
  ```
- [ ] 更新 `docs/archive/2026-10-stages/M4_REPORT.md`：新增「A7 主动巡逻采样」一节
- [ ] 更新 `docs/archive/2026-10-stages/M4_VALIDATION.json`：thunderbolt字段
- [ ] 新增 `docs/reports/FINDINGS.md`：F63-F65（记录新发现）

## 4. 失败应对

### 情况1：导航频繁失败（>20%）

**可能原因**：
- 目标位置在平台边缘，M3导航容差不足
- 怪物移动导致目标位置不再可达

**解决**：
- 增加导航容差到±12px
- 导航前重新检查怪物是否仍在附近（±50px）

### 情况2：有效样本率低于30%

**可能原因**：
- MP读取失败率高（HUD被遮挡）
- 怪物检测召回率下降（遮挡增多）

**解决**：
- 增加技能特效检测作为施法确认的第三条判据
- 放宽遮挡容忍度（但不改A5配置）

### 情况3：某条边始终无法覆盖

**可能原因**：
- 该方向的位置多数不可达（平台限制）
- 该边的预设偏移值有误

**解决**：
- 手动调整 `a7_boundary_positions.json` 该边的offset
- 增加该方向的候选位置数量（例如±5px变体）

## 5. 与第三轮的关键差异

| 维度 | 第三轮（被动原地） | 第四轮（主动巡逻） |
|---|---|---|
| **怪物来源** | 等待固定刷怪点刷新 | 扫描全图现有怪物 |
| **相对位置** | 随机（怪物自然分布） | 主动控制（16个预设） |
| **采样密度** | 单点高频（清空后为0） | 全图分散（持续有怪） |
| **施法确认** | 仅用受击判定 | **MP消耗 + 受击判定** |
| **位置基准** | δ=0~500ms多时刻 | **δ=0（施法瞬间）** |
| **边界覆盖** | 随机（运气） | **保证（预设位置）** |
| **样本产出率** | 18%（96/552） | **预期40%+** |
| **采集时间** | 468按键、206空录像 | **800次、64分钟** |

## 6. 交付

- 提交到 `m4-perception`，**不要合并或推送 main**。
- `docs/archive/2026-10-stages/M4_REPORT.md` 新增「A7 主动巡逻采样」一节：方法、样本统计、MP确认比例、四边拟合值、测试集一致率、人工抽查结果。
- `docs/archive/2026-10-stages/M4_VALIDATION.json` 更新 A7 字段；FINDINGS 新增条目（F63起）。
- 完成后告知用户，由用户转告 Claude 验收。

## 7. Claude 将如何验收

- 重跑 `analyze_skill_sweep.py`，复现样本数、MP确认率、拟合值和测试集一致率；
- 检查MP确认逻辑是否真的优先使用（查看 `casts.json` 的 `mp_confirmation` 字段）；
- 自己另外抽 20 个样本人工核对受击标注；
- 检查训练集和测试集是否按施法编号拆分；
- 确认 A5 的检测配置未被改动，并复跑 60 帧评估。
