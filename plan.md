# Agent Runtime 中文产品计划

## 目标

把当前项目从“Agent Runtime 实验平台”推进成一个真正可用的终端 coding agent。

当前项目已经有 TUI、API 网关、DeepSeek 接入、checkpoint、trace、memory、context builder 和受控文件读取。但这些能力还没有形成真正的 agent：模型会聊天，runtime 会扫描仓库，但模型还不能自主决定读哪些文件、改哪些文件、跑哪些测试、根据错误继续修复。

真正的目标是实现一个模型驱动的循环：

```text
用户任务 -> 构造上下文 -> 调用模型 -> 模型请求工具 -> 执行工具 -> 工具结果回灌模型 -> 继续推理/修改/测试 -> 最终回答
```

## 当前真实能力

已经实现：

- `agent-runtime` 终端入口。
- `/ask` 走 API 网关，可调用 DeepSeek。
- `/run` 走本地 deterministic runtime。
- SQLite 结构化 memory。
- ContextBuilder 字符级预算裁剪。
- checkpoint / resume。
- JSONL trace。
- 文件读取边界控制。
- repo 分析报告生成。
- 基础回归测试。

需要明确的是：现在还不是真正的 Claude Code-like agent。现在的 `/ask` 和 `/run` 是两套分离路径。

## 核心差距

### 1. 模型没有驱动工具

现在 DeepSeek 已经可以通过 `/agent` 决定调用 `list_files`、`read_file`、`search_files`、`summarize_trace`、`edit_file`、`write_file` 和 `run_command`。

目标：让模型输出结构化工具调用，由 runtime 执行，再把结果发回模型。

### 2. 代码修改能力仍然是基础版

现在 `/agent` 已经支持 `edit_file` 和 `write_file`，会展示 diff 并请求用户确认。但它还是 exact text replacement / whole-file write 的基础版，不是成熟的 unified patch application，也没有 undo/session 快照。

目标：升级为更稳健的 patch 工具，支持复杂 diff、回滚和更细粒度的审批。

### 3. 测试-修复循环仍然是基础版

现在 `/agent` 已经支持 `run_command` 白名单命令，并会把测试输出回灌模型。但还没有专门的 repair policy、失败分类和更长任务的 session resume。

目标：让 agent 能稳定运行测试、读取失败输出、修改代码、再次测试，并在多轮失败中保持清晰状态。

### 4. 记忆和压缩没有进入模型循环

现在 memory 和 context builder 是真实存在的，但还没有真正给 DeepSeek 的 agent loop 使用。

目标：模型调用前必须通过 ContextBuilder 组装任务、文件摘要、历史决策和 memory。

## 阶段一：实现 Model Tool Loop（已完成）

目标：让模型可以自主读仓库、提出安全编辑、运行白名单检查命令。

### 任务

1. 新增 `agent_runtime/agent_loop.py`。（已完成）
2. 定义工具调用协议。（已完成）
3. 支持这些工具：（已完成）
   - `list_files`
   - `read_file`
   - `search_files`
   - `summarize_trace`
   - `edit_file`
   - `write_file`
   - `run_command`
4. 模型响应支持两种结构：（已完成）
   - final answer
   - tool call
5. runtime 执行工具后，把工具结果追加到 messages，再次调用模型。（已完成）
6. 每轮记录 trace：（已完成）
   - model_request
   - model_response
   - tool_requested
   - tool_completed
   - tool_failed
   - final_answer
7. TUI 新增：（已完成）

```text
/agent <任务>
```

### 建议工具调用格式

先用简单 JSON fenced block，兼容普通 chat completion：

```json
{
  "type": "tool_call",
  "tool": "read_file",
  "args": {
    "path": "agent_runtime/runtime.py"
  }
}
```

最终回答：

```json
{
  "type": "final",
  "content": "这里是分析结果..."
}
```

### 验收标准

- 输入 `/agent 分析这个项目的 runtime 是怎么工作的`。
- 模型能先调用 `list_files`。
- 模型能选择性调用 `read_file`。
- 最终回答引用实际读到的文件信息。
- trace 中能看到模型调用和工具调用。
- 测试用 fake model 覆盖至少两个工具调用。

### 当前边界

- coding tool loop 已经存在。
- 支持读文件、搜索、trace 摘要、安全编辑和白名单命令。
- 支持 memory hit：重复 `read_file` 会复用 SQLite 中的文件摘要。
- 写文件前会展示 diff，并通过 TUI 请求用户确认。
- 命令执行只允许 pytest、py_compile、git diff 和 git status。
- 仍然没有完整 session resume、复杂 patch application 和长期 repair policy。

## 阶段二：把记忆和上下文压缩接入 Agent Loop

目标：让现有 memory/context 机制真正服务模型。

### 任务

1. 每次 agent loop 开始时创建 `AgentState`。
2. 调用 `ContextBuilder.build(state)`。
3. 把 governed context 放入 system/developer prompt。
4. 工具读取文件后写入 `MemoryStore`：
   - `file_summary`
   - `tool_result`
   - `decision`
5. follow-up 任务优先使用 memory 中的文件摘要。
6. trace 中记录：
   - raw_length
   - governed_length
   - memory_hits

### 验收标准

- 第二次问同一仓库相关问题时，重复文件读取减少。
- trace 能证明 memory hit。
- 回答中可以用已有摘要，而不是每次重新读全部文件。

## 阶段三：安全编辑能力（已完成基础版）

目标：让 agent 可以修改代码，但必须安全、可确认、可回滚。

### 任务

1. 新增写工具：（已完成基础版）
   - `edit_file`
   - `write_file`
2. 所有写操作必须限制在 workspace 内。（已完成）
3. 写入前展示 diff。（已完成）
4. TUI 询问用户确认：（已完成）

```text
Apply this patch? [y/N]
```

5. 记录 edit trace。（已完成）
6. 保存修改前快照，用于后续 undo。（待做）

### 验收标准

- 输入 `/agent 给 README 增加 DeepSeek 配置说明`。
- agent 读取 README。
- agent 生成 patch。
- 用户确认后文件被修改。
- `git diff` 能看到精确改动。
- 用户拒绝时不写文件。

## 阶段四：测试与修复循环（已完成基础命令工具）

目标：让 agent 能完成真实 coding 任务闭环。

### 任务

1. 新增受控 shell 工具。（已完成基础版）
2. 初始只允许白名单命令：（已完成）
   - `python -m pytest -q`
   - `python -m py_compile <file>`
   - `git diff`
   - `git status --short`
3. 捕获：（已完成）
   - exit code
   - stdout
   - stderr
   - duration
4. 失败输出回灌模型。（已完成）
5. 设置最大迭代次数，避免无限循环。（已完成）

### 验收标准

- 输入 `/agent 修复测试失败`。
- agent 运行测试。
- agent 读取失败信息。
- agent 修改代码。
- agent 再次运行测试。
- 最终输出修改摘要和测试结果。

## 阶段五：更像产品的 TUI

目标：让用户感觉这是一个正在工作的 coding agent，而不是脚本拼接。

### 任务

1. 为 agent loop 增加进度输出：
   - thinking
   - reading file
   - proposing patch
   - running tests
   - done
2. 支持 `/status` 查看当前 session。
3. 支持 `/clear` 清空当前会话。
4. 支持 `/sessions` 和 `/resume-session`。
5. 支持模型流式输出。
6. 修复 Windows 中文管道/终端编码问题。

### 验收标准

- 用户能清楚看到 agent 正在读什么、改什么、测什么。
- 不输出大段无用 JSON。
- 错误信息可读。

## 阶段六：评测体系

目标：用数据证明 agent 变得更有用。

### 任务

1. 构造小型 repo fixture。
2. 设计任务：
   - README 修改
   - 简单 bug fix
   - 测试失败修复
   - 项目结构解释
3. 指标：
   - 任务成功率
   - 工具调用次数
   - 文件读取次数
   - memory hit 次数
   - 测试通过率
   - 用户确认次数
   - 失败恢复次数
4. 扩展 `eval_runner.py`。

### 验收标准

- `python -m agent_runtime.eval_runner` 能输出 model-driven agent 指标。
- 报告区分 deterministic runtime 和 model-driven agent loop。

## 近期实现顺序

优先做这些：

1. 安全 patch 工具。
2. 用户审批流程。
3. 测试运行工具。
4. 测试失败回灌模型。
5. ContextBuilder 每轮动态更新。
6. 更完整的 MemoryStore 记录：tool_result、decision、session。
7. session resume。

## 不要现在做的事

- 不要一开始就开放任意 shell。
- 不要自动 git push。
- 不要无确认写文件。
- 不要先做复杂 UI 而推迟 agent loop。
- 不要继续把本地规则当成智能 agent。

## 真正 MVP 的定义

当下面流程能稳定跑通时，才算真正 MVP：

```text
agent-runtime
agent-runtime code_agent> /agent 修复当前项目里的一个测试失败
```

agent 应该能够：

1. 理解任务。
2. 自己决定读哪些文件。
3. 调用工具读取文件。
4. 生成修改方案。
5. 展示 diff 并请求确认。
6. 应用修改。
7. 运行测试。
8. 根据失败继续修。
9. 最后输出：
   - 改了哪些文件
   - 为什么这么改
   - 测试结果
   - 是否还有风险

这才是从 runtime lab 走向真实 coding agent 的关键分界线。
