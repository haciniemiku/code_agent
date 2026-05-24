# Repo Agent Runtime 控制层与上下文治理实验平台

这是一个可本地运行的 Repo Agent 实验项目，用来复现“Agent 读取真实 GitHub 仓库并完成长链路分析任务”里的几个核心工程问题：Runtime 控制层、上下文治理、结构化记忆、Checkpoint / Resume、Run Trace 和回归评测。

## 架构参考

这版主参考 **LangGraph** 的 stateful graph / checkpointer 思路：

- 长任务不再只是一轮 prompt，而是一个可推进、可恢复的 `AgentState`。
- 每轮 step 后保存 checkpoint，resume 时从最近状态继续。
- 状态中显式保存 plan progress、visited files、pending actions、artifacts 和 decisions。

同时借鉴 **OpenAI Agents / Responses API** 一类运行时的事件建模：

- `Run`
- `Step`
- `ToolCall`
- `Artifact`
- `TraceEvent`

所以这个项目可以理解为一个轻量的 “LangGraph-like Repo Agent runtime + OpenAI-style trace schema”。它没有依赖现成 Agent 框架，而是把仓库读取、控制层、上下文构造、工具边界、记忆复用和恢复策略拆开实现，方便面试时讲工程细节。

## 快速运行

对话式终端界面：

```bash
python -m agent_runtime.tui
```

安装为本地命令后：

```bash
pip install -e .
agent-runtime
```

进入后可以直接闲聊，执行仓库任务时推荐显式使用：

```bash
/run 分析这个项目
```

运行模型驱动的 coding agent loop：

```bash
/agent 分析这个项目的 runtime 是怎么工作的
```

`/agent` 支持模型调用 `list_files`、`read_file`、`search_files`、`summarize_trace`、`edit_file`、`write_file` 和 `run_command`。写文件前会展示 diff 并要求确认；命令执行只允许 pytest、py_compile、git diff 和 git status 等白名单命令。

模型 API 网关默认是 mock 模式，不会访问外网。要调用 OpenAI-compatible 服务：

```bash
$env:AGENT_RUNTIME_API_PROVIDER="openai-compatible"
$env:AGENT_RUNTIME_API_KEY="your_api_key"
$env:AGENT_RUNTIME_API_BASE_URL="https://api.openai.com/v1"
$env:AGENT_RUNTIME_API_MODEL="your_model"
agent-runtime
/ask 解释这个项目的架构
```

DeepSeek 可以直接使用内置 provider：

```bash
$env:DEEPSEEK_API_KEY="your_deepseek_key"
agent-runtime
/ask 用三句话介绍你自己
```

如果环境里已经有 `DEEPSEEK_API_KEY`，不需要再设置 `AGENT_RUNTIME_API_PROVIDER`，启动时会自动选择 DeepSeek。
也可以在 TUI 里临时选择 API：

```bash
/api
/api select
/api use deepseek
/api use mock
```

```bash
python -m agent_runtime.demo
python -m agent_runtime.eval_runner --trials 5 --output-dir artifacts
```

读取真实 GitHub 仓库：

```bash
python -m agent_runtime.repo_agent --repo-url https://github.com/pallets/itsdangerous.git --force-clone --output artifacts/real_repo_report.md --json-output artifacts/real_repo_result.json
```

读取本地已有仓库：

```bash
python -m agent_runtime.repo_agent --repo-path real_repos/pallets__itsdangerous --output artifacts/real_repo_report.md --json-output artifacts/real_repo_result.json
```

回放某次 run 的 trace：

```bash
python -m agent_runtime.trace_replay .agent_runs/traces/<run_id>.jsonl
```

运行测试：

```bash
python -m pytest -q
```

## 运行产物

- `.agent_runs/checkpoints/`：每轮 checkpoint。
- `.agent_runs/traces/`：JSONL trace。
- `.agent_runs/memory.sqlite3`：SQLite 结构化记忆库。
- `artifacts/runtime_report.md`：demo 任务产物。
- `artifacts/experiment_report.md`：多场景实验报告。
- `artifacts/experiment_results.json`：原始实验指标。
- `artifacts/real_repo_report.md`：真实 GitHub 仓库分析报告。
- `artifacts/real_repo_result.json`：真实仓库实验原始指标。
- `docs/resume_bullets.tex`：按真实实验数据改写后的 LaTeX 简历项目描述。

## 核心模块

- `agent_runtime.models`：run、step、tool call、artifact、checkpoint、agent state 等状态对象。
- `agent_runtime.agent_loop`：模型驱动的 coding agent loop，让模型通过 JSON 协议请求读文件、搜索、trace 摘要、安全编辑和白名单测试命令。
- `agent_runtime.api_gateway`：模型 API 网关，提供 mock 模式和 OpenAI-compatible HTTP 调用，统一配置、超时、重试和响应解析。
- `agent_runtime.runtime`：runtime 控制层，统一管理 step 推进、工具执行、上下文构造、checkpoint 和 trace。
- `agent_runtime.context`：分层上下文构造，组合近期对话、任务计划、文件摘要、关键决策和长期记忆。
- `agent_runtime.memory`：SQLite memory store，保存文件摘要、工具结果、关键决策和 follow-up 可复用状态。
- `agent_runtime.checkpoint`：checkpoint / resume 持久化与 workspace fingerprint。
- `agent_runtime.tools`：tool adapter，把文件系统能力封装成受控工具，并阻断 workspace 越界访问。
- `agent_runtime.repo_agent`：Repo Agent 入口，支持本地 repo 路径和 GitHub URL shallow clone。
- `agent_runtime.tui`：对话式终端入口，支持闲聊识别，并通过 `/run` 和 slash commands 触发 workspace 任务、demo、回归实验、真实仓库分析和 trace 回放。
- `agent_runtime.trace_replay`：读取 JSONL trace，统计事件、工具调用、memory hit 和 context build 指标。
- `agent_runtime.eval_runner`：多场景回归实验，覆盖上下文压缩、记忆复用、中断恢复、workspace drift 和工具边界。

## 真实仓库实验结果

最近一次真实 GitHub 仓库实验命令：

```bash
python -m agent_runtime.repo_agent --repo-url https://github.com/pallets/itsdangerous.git --force-clone --output artifacts/real_repo_report.md --json-output artifacts/real_repo_result.json
```

结果摘要：

- 仓库：`pallets/itsdangerous`
- 首轮真实读取并摘要源码/配置/文档文件：29 个。
- follow-up 阶段 memory hit：29 次。
- follow-up 重复文件读取：0 次。
- 平均 raw prompt：11176 chars。
- 平均 governed prompt：3112 chars。
- 上下文压缩：72.2%。

完整报告见 `artifacts/real_repo_report.md`，原始指标见 `artifacts/real_repo_result.json`。

## 面试讲法

这个项目的重点不是“调了一个大模型 API”，而是把 Agent 长任务里的工程问题拆开：

- 仓库怎么接入：GitHub URL 先 shallow clone 到本地受控目录，再由 Repo Agent 读取文件系统。
- 状态怎么建模：run、step、tool call、artifact、checkpoint。
- 上下文怎么治理：计划、摘要、决策、近期对话和长期记忆分层。
- 工具怎么封装：通过 Tool Adapter 控制 workspace 边界和工具结果结构。
- 失败怎么恢复：每轮 step 后 checkpoint，resume 时做 workspace fingerprint 校验。
- 怎么证明有效：在真实 GitHub 仓库上跑 first pass / follow-up，对比文件读取次数、memory hit 和 context build 指标。
