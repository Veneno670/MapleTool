# CPU 并行感知验证（2026-10-14）

同一帧的玩家检测在感知线程执行，怪物检测交给一个可复用的工作线程。两者结束后再更新投影、跟踪和攻击范围；预测帧不提交怪物检测。每次 process 同步收尾，不跨帧积压任务。

`perception.parallel_detection: true` 为默认配置；设为 false 可回退串行。OpenCV 内部线程仍为 1，OpenCL 设置不变。关闭感知循环时释放线程池，玩家检测异常时等待已提交任务结束，地图更换与整帧处理互斥。

## 本机离线回放结果

9800X3D；项目 Python/OpenCV 环境；每组 30 张现有截图、6 轮，每种模式 180 个计时样本。每轮交替运行顺序，每个引擎预热 3 次；正式性能复测未与 pytest 同时运行。

| 场景 | 串行平均 | 并行平均 | 平均耗时减少 | 串行 P95 | 并行 P95 |
|---|---:|---:|---:|---:|---:|
| walking/20261009-234505 | 31.490 ms | 26.576 ms | 15.6% | 45.351 ms | 31.992 ms |
| five-species/20261010-001809 | 41.628 ms | 37.417 ms | 10.1% | 60.113 ms | 43.375 ms |

所有回放模式的玩家、怪物跟踪、攻击结果和错误输出完全一致。两组每组均有 30 帧检出玩家；多怪组累计 148 个跟踪输出（不是独立怪物数）。回放使用 index.jsonl 的位姿与朝向，重建递增时间戳。

这些结果是感知处理耗时，不是实时预览 FPS 或实机 CPU 占用改善。运行中的桥接已关闭，本轮未重新启动游戏或宿主，未发送游戏输入；实时预览、定位争抢和实机切图仍需下次运行确认。

## 复测

在项目根目录运行：

```powershell
.venv/Scripts/python.exe -m tools.benchmark_perception_cpu --image-dir .runtime/datasets/m4/walking/20261009-234505 --map-id 103010000 --frames 30 --rounds 6
.venv/Scripts/python.exe -m tools.benchmark_perception_cpu --image-dir .runtime/datasets/m4/five-species/20261010-001809 --map-id 103010000 --frames 30 --rounds 6
```

宿主运行时可省略 image-dir/map-id，从只读桥接获取同帧截图与位姿；脚本不会修改运行中宿主的配置，也不会控制游戏。基准运行会额外占用 CPU，应避免与其他性能测试同时进行。

## 回归覆盖

并发同步屏障验证两个检测确实重叠且使用同一图像/时间戳；覆盖玩家失败收尾、怪物失败恢复、预测帧不扫描怪物、关闭后拒绝工作、换图清除旧跟踪状态。真实地图切换测试改用真实 PerceptionEngine，避免测试替身遗漏生命周期接口。

最终默认测试集：1065 passed（99.37 秒）。另行执行地图切换、感知引擎、M7 live_host/core_adapter 集成测试：50 passed（与默认测试集部分重叠）。git diff --check 与修改模块编译检查通过。
