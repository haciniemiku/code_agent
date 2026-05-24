from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .api_gateway import ApiGateway, GatewayMessage
from .context import ContextBuilder
from .memory import MemoryStore
from .models import AgentState, RuntimePaths
from .tools import ToolAdapter
from .trace import TraceRecorder
from .trace_replay import render_summary, summarize_trace


MAX_TOOL_RESULT_CHARS = 6000
DEFAULT_MAX_TURNS = 8


AGENT_SYSTEM_PROMPT = """You are a repo coding agent.

You can inspect the current workspace using tools. Respond with exactly one JSON object.

Tool call format:
{"type":"tool_call","tool":"list_files","args":{"pattern":"**/*.py"}}
{"type":"tool_call","tool":"read_file","args":{"path":"agent_runtime/runtime.py"}}
{"type":"tool_call","tool":"search_files","args":{"query":"AgentRuntime"}}
{"type":"tool_call","tool":"summarize_trace","args":{"path":".agent_runs/traces/run_id.jsonl"}}

Final answer format:
{"type":"final","content":"Your concise answer here."}

Rules:
- Use tools before making claims about repository code.
- Read only the files needed for the task.
- Do not request write/edit/shell tools. This loop is read-only.
- Keep final answers grounded in tool results.
"""


@dataclass(frozen=True)
class ModelAction:
    type: str
    content: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentLoopResult:
    run_id: str
    final_answer: str
    tool_calls: list[dict[str, Any]]
    trace_path: str
    completed: bool


class AgentLoop:
    """A model-driven, read-only tool loop for repository inspection tasks."""

    def __init__(
        self,
        workspace: str | Path,
        gateway: ApiGateway | None = None,
        context_budget_chars: int = 6000,
        max_turns: int = DEFAULT_MAX_TURNS,
    ):
        self.workspace = Path(workspace).resolve()
        self.paths = RuntimePaths.under(self.workspace)
        for path in (self.paths.root, self.paths.traces, self.paths.artifacts):
            path.mkdir(parents=True, exist_ok=True)
        self.gateway = gateway or ApiGateway()
        self.memory = MemoryStore(self.paths.memory_db)
        self.tools = ToolAdapter(self.workspace, self.paths.artifacts)
        self.context = ContextBuilder(self.memory, context_budget_chars)
        self.traces = TraceRecorder(self.paths.traces)
        self.max_turns = max_turns

    def run(self, task: str) -> AgentLoopResult:
        state = AgentState(
            task=task,
            workspace=str(self.workspace),
            plan=["understand task", "inspect repository with tools", "answer with evidence"],
        )
        context = self.context.build(state)
        self.traces.record(
            state.run_id,
            "context_build",
            {
                "raw_length": context.raw_length,
                "governed_length": context.governed_length,
                "memory_hits": context.memory_hits,
            },
        )

        messages = [
            GatewayMessage(role="system", content=AGENT_SYSTEM_PROMPT),
            GatewayMessage(
                role="system",
                content=(
                    "Current governed context follows. Use it as memory, but verify repository facts with tools.\n\n"
                    + context.prompt
                ),
            ),
            GatewayMessage(role="user", content=task),
        ]
        tool_calls: list[dict[str, Any]] = []

        for turn in range(self.max_turns):
            self.traces.record(
                state.run_id,
                "model_request",
                {"turn": turn, "message_count": len(messages), "provider": self.gateway.config.provider},
            )
            response = self.gateway.complete(messages)
            self.traces.record(
                state.run_id,
                "model_response",
                {
                    "turn": turn,
                    "provider": response.provider,
                    "model": response.model,
                    "content": response.content[:2000],
                },
            )
            messages.append(GatewayMessage(role="assistant", content=response.content))

            action = parse_model_action(response.content)
            if action.type == "final":
                answer = action.content or response.content
                self.traces.record(state.run_id, "final_answer", {"turn": turn, "content": answer[:2000]})
                return AgentLoopResult(
                    run_id=state.run_id,
                    final_answer=answer,
                    tool_calls=tool_calls,
                    trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
                    completed=True,
                )

            if action.type != "tool_call":
                answer = response.content
                self.traces.record(state.run_id, "final_answer", {"turn": turn, "content": answer[:2000]})
                return AgentLoopResult(
                    run_id=state.run_id,
                    final_answer=answer,
                    tool_calls=tool_calls,
                    trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
                    completed=True,
                )

            self.traces.record(
                state.run_id,
                "tool_requested",
                {"turn": turn, "tool": action.tool, "args": action.args},
            )
            result = self.execute_tool(action, state)
            tool_calls.append({"tool": action.tool, "args": action.args, "result": result[:1000]})
            self.traces.record(
                state.run_id,
                "tool_completed",
                {"turn": turn, "tool": action.tool, "args": action.args, "result": result[:2000]},
            )
            messages.append(
                GatewayMessage(
                    role="user",
                    content=(
                        "Tool result. Continue with another tool_call or final JSON answer.\n\n"
                        f"tool={action.tool}\n"
                        f"result:\n{result}"
                    ),
                )
            )

        answer = "Agent stopped before a final answer because max_turns was reached."
        self.traces.record(state.run_id, "agent_stopped", {"reason": "max_turns", "max_turns": self.max_turns})
        return AgentLoopResult(
            run_id=state.run_id,
            final_answer=answer,
            tool_calls=tool_calls,
            trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
            completed=False,
        )

    def execute_tool(self, action: ModelAction, state: AgentState) -> str:
        if action.tool == "list_files":
            pattern = str(action.args.get("pattern") or "**/*")
            result = self.tools.list_files(pattern)
            return truncate_tool_result("\n".join(result.value))

        if action.tool == "read_file":
            path = require_arg(action.args, "path")
            memory_key = f"file:{path}"
            remembered = self.memory.get(memory_key)
            if remembered is not None:
                summary = remembered.value.get("summary", "")
                self.traces.record(state.run_id, "memory_hit", {"key": memory_key, "path": path})
                return truncate_tool_result(f"[memory hit]\n{summary}")

            result = self.tools.read_file(path)
            summary = summarize_file(path, result.value)
            state.visited_files[path] = summary
            self.memory.put(memory_key, "file_summary", {"path": path, "summary": summary}, run_id=state.run_id)
            return truncate_tool_result(result.value)

        if action.tool == "search_files":
            query = require_arg(action.args, "query").lower()
            pattern = str(action.args.get("pattern") or "**/*")
            matches = []
            for path in self.tools.list_files(pattern).value:
                haystack = path.lower()
                if query in haystack:
                    matches.append(path)
                    continue
                try:
                    text = self.tools.read_file(path).value.lower()
                except Exception:  # noqa: BLE001 - unreadable files are simply not search hits.
                    continue
                if query in text:
                    matches.append(path)
                if len(matches) >= 50:
                    break
            return truncate_tool_result("\n".join(matches) or "No matches.")

        if action.tool == "summarize_trace":
            path = require_arg(action.args, "path")
            trace_path = (self.workspace / path).resolve()
            if not trace_path.is_relative_to(self.workspace):
                raise ValueError(f"trace path escapes workspace: {path}")
            return truncate_tool_result(render_summary(summarize_trace(trace_path)))

        raise ValueError(f"unsupported read-only tool: {action.tool}")


def parse_model_action(content: str) -> ModelAction:
    data = extract_json_object(content)
    if data is None:
        return ModelAction(type="final", content=content)
    action_type = str(data.get("type") or "final")
    if action_type == "tool_call":
        return ModelAction(
            type="tool_call",
            tool=str(data.get("tool") or ""),
            args=data.get("args") if isinstance(data.get("args"), dict) else {},
        )
    return ModelAction(type="final", content=str(data.get("content") or content))


def extract_json_object(content: str) -> dict[str, Any] | None:
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, flags=re.DOTALL | re.IGNORECASE)
    candidates = [fenced.group(1)] if fenced else []
    stripped = content.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)
    object_match = re.search(r"(\{.*\})", content, flags=re.DOTALL)
    if object_match:
        candidates.append(object_match.group(1))

    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def require_arg(args: dict[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing required tool arg: {name}")
    return value.strip()


def truncate_tool_result(value: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "\n[truncated]"


def summarize_file(path: str, content: str) -> str:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    head = " ".join(lines[:5]) or "empty file"
    return f"{path} contains {len(lines)} non-empty lines. Head: {head[:320]}"
