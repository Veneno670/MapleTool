# 早期诊断工具归档

状态：历史源码，2026-10-22 从正式工具目录归档。当前 `src/`、`m7/`、`scripts/` 和测试未引用这些入口。源码字节原样保存，后缀改为 `.py.txt`，不作为可执行命令或可导入模块。

| 原路径 | 归档文件 | 归档原因 |
|---|---|---|
| `tools/input_test.py` | [input_test.py.txt](input_test.py.txt) | 引用不存在的 `src.runtime.phase1_runtime`，并依赖已移除的 `PROJECT_ROOT`、`configure_logging` 和旧 `config.json` 配置 |
| `tools/window_debug.py` | [window_debug.py.txt](window_debug.py.txt) | 使用已移除的配置常量、日志接口及旧配置对象结构 |
| `tools/capture_viewer.py` | [capture_viewer.py.txt](capture_viewer.py.txt) | 使用旧捕获模块和旧配置、日志接口 |
| `tools/phase1_metrics.py` | [phase1_metrics.py.txt](phase1_metrics.py.txt) | 仅由上述旧捕获查看器引用，作为配套源码一并保留 |

如需恢复功能，应先按当前接口适配并验证，不直接将归档复制回去运行。当前命令与工具入口见[项目 README](../../../README.md)；现行工具仍位于 `tools/`。
