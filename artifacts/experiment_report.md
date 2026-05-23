# Agent Runtime 实验报告

## 实验范围

本次实验覆盖上下文治理、结构化记忆复用、Checkpoint / Resume、workspace drift 检测和工具边界控制。每个场景重复运行多次，结果来自本地脚本实际执行，不使用手工填写的指标。

## 核心结果

- 上下文治理：15 组样本，平均 raw prompt 17039 chars，平均 governed prompt 5976 chars，平均压缩 61.5%。
- 结构化记忆：5 轮 follow-up，首轮实际读取 150 次，follow-up 实际重复读取 0 次，平均重复读取减少 100.0%。
- Checkpoint / Resume：5 次中断恢复，恢复成功率 100.0%，workspace drift 检测率 100.0%。
- 工具边界：5 次越界读取尝试，阻断率 100.0%。

## 场景明细

### Context Governance

| trial | scenario | raw | governed | compression | memory hits |
| --- | --- | ---: | ---: | ---: | ---: |
| 0 | short_followup | 9778 | 5781 | 40.9% | 30 |
| 0 | repo_sweep | 15022 | 5990 | 60.1% | 30 |
| 0 | long_debug | 21226 | 5990 | 71.8% | 30 |
| 1 | short_followup | 10467 | 5990 | 42.8% | 30 |
| 1 | repo_sweep | 15870 | 5990 | 62.3% | 30 |
| 1 | long_debug | 22234 | 5990 | 73.1% | 30 |
| 2 | short_followup | 11156 | 5990 | 46.3% | 30 |
| 2 | repo_sweep | 16719 | 5990 | 64.2% | 30 |
| 2 | long_debug | 23242 | 5990 | 74.2% | 30 |
| 3 | short_followup | 11845 | 5990 | 49.4% | 30 |
| 3 | repo_sweep | 17568 | 5990 | 65.9% | 30 |
| 3 | long_debug | 24250 | 5990 | 75.3% | 30 |
| 4 | short_followup | 12534 | 5990 | 52.2% | 30 |
| 4 | repo_sweep | 18417 | 5990 | 67.5% | 30 |
| 4 | long_debug | 25258 | 5990 | 76.3% | 30 |

### Memory Reuse

| trial | files | first reads | follow-up reads | memory hits | repeated read reduction |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 20 | 20 | 0 | 20 | 100.0% |
| 1 | 25 | 25 | 0 | 25 | 100.0% |
| 2 | 30 | 30 | 0 | 30 | 100.0% |
| 3 | 35 | 35 | 0 | 35 | 100.0% |
| 4 | 40 | 40 | 0 | 40 | 100.0% |

### Resume And Boundary

| trial | completed after interrupt | completed after resume | drift detected | checkpoints | trace events |
| --- | --- | --- | --- | ---: | ---: |
| 0 | False | True | True | 3 | 9 |
| 1 | False | True | True | 3 | 9 |
| 2 | False | True | True | 3 | 9 |
| 3 | False | True | True | 3 | 9 |
| 4 | False | True | True | 3 | 9 |

## 可用于简历的真实描述

- 参考 LangGraph 的 stateful graph/checkpointer 思路和 OpenAI Agents 风格的 run-step-tool-call-trace 事件模型，二次实现了一个轻量 Agent Runtime 控制层。
- 设计分层上下文构造策略，将任务计划、关键决策、文件摘要和近期对话按优先级组装；在 15 组本地回归样本中，平均 prompt 长度从 17039 chars 降至 5976 chars，平均压缩 61.5%。
- 将文件摘要、计划和产物索引写入 SQLite memory store；在 follow-up 场景中，首轮读取 150 次文件，后续重复读取降至 0 次，平均减少 100.0%。
- 实现 checkpoint/resume 与 workspace fingerprint 校验；在 5 次模拟中断实验中恢复成功率 100.0%，并能记录 drift 决策到 trace。
- 记录 context build、tool call、memory hit、resume、step completed 等 JSONL trace，为后续 AgentOps 分析和回归复盘提供可回放数据。

## 面试讲法提示

这个项目的重点不是“接了一个大模型 API”，而是把 Agent 长任务里的工程问题拆开：状态怎么建模、上下文怎么裁剪、工具怎么封装、失败怎么恢复、实验怎么验证。面试时可以按一次 run 的生命周期来讲：创建 state -> 构造 context -> 执行 tool adapter -> 写 memory/trace -> checkpoint -> resume。
