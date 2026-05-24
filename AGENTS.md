# AGENTS.md

## Project Summary

This repository is a local experiment for a repo-oriented agent runtime. It is not a full Claude Code replacement. The project explores the engineering layers behind long-running coding agents:

- runtime state management for multi-step tasks
- context construction and compression
- structured memory reuse across follow-up runs
- checkpoint and resume
- JSONL run tracing
- controlled file-system tools
- a terminal interface
- a lightweight model API gateway

The central idea is to separate the "agent runtime" concerns from the model provider. The deterministic runtime can list files, summarize candidates, persist memory, write artifacts, record traces, and replay traces. The model-driven `/agent` loop can call tools, consume tool results, propose approved edits, and run allowlisted checks through the same controlled workspace boundary.

## Main Entry Points

- `agent_runtime.tui`: prompt-driven terminal interface exposed as `agent-runtime`.
- `agent_runtime.agent_loop`: model-driven coding loop for repository inspection, approved file edits, and allowlisted checks.
- `agent_runtime.api_gateway`: model API gateway for mock, DeepSeek, and OpenAI-compatible providers.
- `agent_runtime.runtime`: minimal stateful runtime controller for repository tasks.
- `agent_runtime.repo_agent`: CLI wrapper for analyzing a local or cloned GitHub repository.
- `agent_runtime.eval_runner`: regression experiments for context compression, memory reuse, resume, and tool boundaries.
- `agent_runtime.trace_replay`: JSONL trace summarizer.
- `agent_runtime.tools`: controlled file-system tool adapter.

## Commands

Install the local command:

```bash
python -m pip install -e .
```

Start the terminal UI:

```bash
agent-runtime
```

Useful TUI commands:

```text
/api              show API gateway configuration
/api select       interactively select a provider
/api use <name>   switch provider from the prompt
/ask <text>       ask the configured model provider
/agent <task>     run the model-driven coding agent loop
/run <task>       run the local workspace runtime
/repo             analyze a local repository
/github           clone and analyze a GitHub repository
/trace            replay a trace file
/traces           list recent trace files
/eval             run regression experiments
/help             show command help
/exit             quit
```

Run tests:

```bash
python -m pytest -q
```

## API Gateway Configuration

Provider selection is available inside the TUI with `/api`, `/api select`, and `/api use <provider>`. If `DEEPSEEK_API_KEY` is present and no provider is explicitly configured, the gateway auto-selects DeepSeek. Otherwise it falls back to `mock`, which never calls the network.

DeepSeek auto-detection:

```powershell
$env:DEEPSEEK_API_KEY="your_deepseek_key"
$env:DEEPSEEK_API_MODEL="deepseek-v4-pro"
```

`AGENT_RUNTIME_API_PROVIDER=deepseek` is still accepted as an explicit override, but normal users should not need it.

Generic OpenAI-compatible endpoint:

```powershell
$env:AGENT_RUNTIME_API_PROVIDER="openai-compatible"
$env:AGENT_RUNTIME_API_KEY="your_api_key"
$env:AGENT_RUNTIME_API_BASE_URL="https://api.openai.com/v1"
$env:AGENT_RUNTIME_API_MODEL="your_model"
```

The gateway uses `/chat/completions`, applies a timeout, retries retryable HTTP/network failures, wraps timeout errors, and redacts API keys in `/api` output.

## Agent Loop Behavior

`AgentLoop.run(task)` is the model-driven path behind `/agent`.

Supported tools:

- `list_files`: list workspace files through `ToolAdapter`.
- `read_file`: read a workspace file and cache a file summary in SQLite memory.
- `search_files`: search file names and file contents.
- `summarize_trace`: replay and summarize a trace JSONL file.
- `edit_file`: exact text replacement with diff preview and user approval.
- `write_file`: create or replace a file with diff preview and user approval.
- `run_command`: run allowlisted commands only.

The parser accepts the local JSON protocol as well as DeepSeek DSML-style tool calls such as:

```text
<｜｜DSML｜｜tool_calls>
{"type":"read_file","args":{"path":"README.md"}}
</｜｜DSML｜｜tool_calls>
```

It also supports multiple tool calls in one model response and normalizes absolute workspace paths back to relative paths before tool execution.

## Runtime Behavior

`AgentRuntime.start(task)` currently follows a fixed three-step plan:

1. List files in the workspace and identify candidate source/docs/config files.
2. Read and summarize candidates, using SQLite memory to skip files already summarized.
3. Write a markdown artifact under `artifacts/runtime_report.md`.

Each step records trace events under `.agent_runs/traces/` and saves checkpoints under `.agent_runs/checkpoints/`.

The deterministic runtime is still useful for repeatable experiments. The model-driven `/agent` path is the coding-agent path.

## Important Constraints

- Do not commit API keys or generated secrets.
- Do not commit `.agent_runs/`, `*.egg-info/`, local clone directories, or transient artifacts.
- The workspace may contain user changes. Do not revert user edits unless explicitly asked.
- `docs/resume_bullets.tex` is a user-facing resume artifact and may be dirty during development.
- Prefer small, focused changes with tests.
- Keep dependencies minimal unless a feature clearly needs one.

## Current Product Boundary

This project is best described as a learning/runtime lab:

- Good for demonstrating agent state, memory, trace, checkpoint, controlled tool boundaries, and a model-driven tool loop.
- Good for showing a model gateway can drive repository tools through a terminal surface.
- Still not a full Claude Code replacement.

The first coding-agent bridge now exists: `/agent` lets the model request tools, continue from tool results, propose file edits for approval, and run allowlisted checks. The remaining major gaps are robust patch application, session persistence, streaming UX, broader repair loops, and a more complete approval/sandbox model.

## Recommended Next Steps

1. Improve patch tools from exact text replacement to robust unified patch application.
2. Add session persistence and `/resume-session`.
3. Add multi-step test failure repair policies and better stop conditions.
4. Feed updated ContextBuilder and MemoryStore state into every model turn, not only loop startup.
5. Add streaming/progress UX for model responses and tool execution.
6. Add an approval layer for broader shell commands.
