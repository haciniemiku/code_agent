# Agent Runtime 中文产品计划

## 目标

把当前项目从 “Agent Runtime 实验平台” 推进成一个真正可用的终端 coding agent。

当前项目已经有 TUI、API 网关、DeepSeek 自动接入、checkpoint、trace、SQLite memory、ContextBuilder、受控工具边界，以及模型驱动的 `/agent` loop。也就是说，它已经不是单纯的规则扫描器：模型现在可以自己请求读文件、搜索、摘要 trace、提出编辑、写文件，并运行白名单检查命令。

但它还不是 Claude Code 级别的产品。现在的核心状态是：真实 agent MVP 已经成形，工程闭环还比较薄。主要差距在 patch 稳健性、长 session 恢复、每轮上下文治理、测试失败修复策略、流式进度展示和更成熟的权限模型。

目标循环：

```text
用户任务 -> 构造上下文 -> 调用模型 -> 模型请求工具 -> 执行工具 -> 工具结果回灌模型 -> 继续推理/修改/测试 -> 最终回答
```

## 当前真实能力

已经实现：

- `agent-runtime` 终端入口。
- `/api`、`/api select`、`/api use <provider>`，支持用户在 TUI 内选择 API。
- 如果存在 `DEEPSEEK_API_KEY` 且没有显式 provider，自动选择 DeepSeek。
- `/ask` 走 API 网关，可调用 DeepSeek 或 OpenAI-compatible endpoint。
- `/agent` 走模型驱动 coding loop。
- `/run` 保留本地 deterministic runtime，用于可重复的仓库扫描实验。
- SQLite 结构化 memory。
- ContextBuilder 字符预算裁剪。
- checkpoint / resume 的基础设施。
- JSONL trace 和 trace replay。
- 受控文件读取、搜索、写入和命令执行边界。
- `edit_file` / `write_file` 写入前展示 diff 并请求用户确认。
- `run_command` 只允许 pytest、py_compile、git diff、git status 等白名单命令。
- 支持普通 JSON 工具调用、多个工具调用同轮执行、DeepSeek DSML 风格工具调用。
- 基础回归测试覆盖 API gateway、agent loop、TUI routing、编辑审批和命令执行。

需要明确的是：

- `/agent` 是真实 coding-agent 路径。
- `/ask` 是普通聊天路径。
- `/run` 是 deterministic runtime 路径。
- 当前产品可以演示真实模型-工具循环，但还不能宣称完整替代 Claude Code。

## 核心差距

### 1. Tool loop 已有，协议还不够产品化

现在 DeepSeek 已经可以通过 `/agent` 调用 `list_files`、`read_file`、`search_files`、`summarize_trace`、`edit_file`、`write_file` 和 `run_command`。同时支持 DeepSeek DSML 工具块和同轮多个工具调用。

下一步目标：把工具协议做得更稳定，优先支持严格 schema 校验、错误自修正提示、工具调用重试和更清楚的模型指令。

### 2. 代码修改能力仍然是基础版

现在 `/agent` 已经支持受控写文件，会展示 diff 并请求用户确认。但它主要依赖 exact text replacement 和 whole-file write，不是成熟的 unified patch application，也没有 undo/session 快照。

下一步目标：实现稳健 patch 工具，支持复杂 diff、冲突提示、回滚和更细粒度审批。

### 3. 测试-修复循环仍然是基础版

现在 `/agent` 可以运行白名单命令，并把 stdout/stderr/exit code 回灌给模型。模型理论上可以根据失败继续修。

下一步目标：加入明确 repair policy，包括失败分类、最大重试策略、测试选择策略、失败后必须读哪些文件、何时停止并向用户说明风险。

### 4. 记忆和压缩是半接入状态

现在 memory 和 ContextBuilder 都是真实存在的。`read_file` 会写入 SQLite 文件摘要，重复读取会产生 memory hit；agent loop 启动时也能构造初始上下文。

当前不足：每一轮工具调用后还没有重新治理上下文；`tool_result`、`decision`、`session` 级记忆还不完整；follow-up 任务还没有形成稳定 session 语义。

下一步目标：每轮模型调用前都基于最新 state 重建 governed context，并把文件摘要、工具结果、关键决策、计划进度和历史 artifact 纳入上下文预算。

### 5. TUI 还不像成熟 coding agent

现在 TUI 能工作，但输出仍偏工程调试风格。用户希望的是像 Claude Code 那样：输入自然语言后，agent 清楚展示正在读什么、想改什么、运行了什么检查、最终结论是什么，而不是把原始工具 JSON 扔给用户。

下一步目标：增加进度事件、隐藏无用 JSON、保留必要 trace 链接、支持 streaming、支持 session status 和 resume。

## 阶段一：Model Tool Loop（已完成）

目标：让模型可以自主读仓库、提出安全编辑、运行白名单检查命令。

已完成：

1. 新增 `agent_runtime/agent_loop.py`。
2. 定义本地 JSON 工具调用协议。
3. 支持 DeepSeek DSML 风格工具调用。
4. 支持同一轮模型响应中的多个工具调用。
5. 支持绝对 workspace 路径归一化为相对路径。
6. 支持工具：
   - `list_files`
   - `read_file`
   - `search_files`
   - `summarize_trace`
   - `edit_file`
   - `write_file`
   - `run_command`
7. 工具执行结果会回灌模型继续推理。
8. trace 记录：
   - `model_request`
   - `model_response`
   - `tool_requested`
   - `tool_completed`
   - `tool_failed`
   - `edit_proposed`
   - `edit_applied`
   - `edit_rejected`
   - `final_answer`
9. TUI 支持：

```text
/agent <任务>
```

当前边界：

- 依赖文本协议解析工具调用，不是 provider-native tool calling。
- 工具 schema 和错误恢复还需要加强。
- 最终输出仍需要更像产品，而不是调试日志。

## 阶段二：记忆和上下文治理（部分完成）

目标：让 memory/context 机制真正服务模型，而不是只作为实验指标。

已完成：

1. SQLite `MemoryStore` 存在。
2. `ContextBuilder` 存在。
3. `read_file` 会缓存文件摘要。
4. 重复 `read_file` 会复用 memory summary。
5. trace 中能看到 memory hit 相关事件。

待做：

1. 每轮模型调用前动态重建 governed context。
2. 写入更多结构化 memory：
   - `tool_result`
   - `decision`
   - `session`
   - `artifact`
3. follow-up 任务复用历史 session。
4. trace 记录更完整的 context 指标：
   - raw length
   - governed length
   - memory hit count
   - dropped context reason

验收标准：

- 第二次问同一仓库相关问题时，重复文件读取减少。
- trace 能证明 memory hit。
- 回答能引用已有摘要，同时在需要精确内容时重新读文件。

## 阶段三：安全编辑能力（已完成基础版）

目标：让 agent 可以修改代码，但必须安全、可确认、可回滚。

已完成：

1. `edit_file`：精确文本替换。
2. `write_file`: 新建或覆盖文件。
3. 所有写操作限制在 workspace 内。
4. 写入前展示 diff。
5. TUI 询问用户确认。
6. 记录 edit trace。
7. 用户拒绝时不写文件。

待做：

1. unified patch application。
2. patch 冲突诊断。
3. 修改前快照和 undo。
4. 多文件 patch 的整体审批。
5. 更清晰的 diff UI。

验收标准：

- `/agent 给 README 增加 DeepSeek 配置说明` 能读文件、生成 diff、等待确认、应用修改。
- `git diff` 能看到精确改动。
- 用户拒绝时工作区不变。

## 阶段四：测试与修复循环（已完成基础命令工具）

目标：让 agent 能完成真实 coding 任务闭环。

已完成：

1. 新增受控 `run_command`。
2. 只允许白名单命令：
   - `python -m pytest ...`
   - `python -m py_compile ...`
   - `git diff`
   - `git status`
   - `git status --short`
3. 捕获 exit code、stdout、stderr、duration。
4. 命令结果回灌模型。
5. 设置最大迭代次数，避免无限循环。

待做：

1. 测试失败分类。
2. 自动选择最小测试集。
3. 失败后强制模型先解释再编辑。
4. 多轮失败停止条件。
5. 最终报告包含修改摘要、测试结果、残余风险。

## 阶段五：更像产品的 TUI

目标：让用户感觉这是一个正在工作的 coding agent，而不是脚本拼接。

待做：

1. 为 agent loop 增加进度输出：
   - thinking
   - reading file
   - searching
   - proposing patch
   - running tests
   - done
2. 默认隐藏原始工具 JSON，只显示人类可读状态。
3. 支持 `/status` 查看当前 session。
4. 支持 `/clear` 清空当前会话。
5. 支持 `/sessions` 和 `/resume-session`。
6. 支持模型流式输出。
7. 修复 Windows 中文终端编码展示问题。

验收标准：

- 用户能清楚看到 agent 正在读什么、改什么、测什么。
- 不输出大段无用 JSON。
- 错误信息可读。

## 阶段六：评测体系

目标：用数据证明 agent 变得更有用。

待做：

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
4. 扩展 `eval_runner.py`，区分 deterministic runtime 和 model-driven agent loop。

## 近期实现顺序

优先做这些：

1. 实现 robust unified patch application 和 undo。
2. 每轮工具调用后重建 ContextBuilder governed context。
3. 扩展 MemoryStore，记录 `tool_result`、`decision`、`session`。
4. 增加 `/sessions` 和 `/resume-session`。
5. 加入测试失败 repair policy。
6. 改造 TUI 输出，隐藏原始 JSON，展示清晰进度。
7. 增加 model-driven agent eval fixture。

## 暂时不要做的事

- 不要开放任意 shell。
- 不要自动 git push。
- 不要无确认写文件。
- 不要把 deterministic `/run` 包装成智能 agent。
- 不要先堆复杂 UI 而推迟 agent loop 的可靠性。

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
