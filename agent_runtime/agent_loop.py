from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from difflib import unified_diff
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .api_gateway import ApiGateway, GatewayMessage
from .context import ContextBuilder
from .memory import MemoryStore
from .models import AgentState, RuntimePaths
from .session import AgentSession, SessionStore
from .tools import ToolAdapter
from .trace import TraceRecorder
from .trace_replay import render_summary, summarize_trace


MAX_TOOL_RESULT_CHARS = 6000
DEFAULT_MAX_TURNS = 8
SUPPORTED_TOOL_TYPES = {
    "list_files",
    "read_file",
    "search_files",
    "summarize_trace",
    "edit_file",
    "write_file",
    "run_command",
}


AGENT_SYSTEM_PROMPT = """You are a repo coding agent.

You can inspect and safely modify the current workspace using tools. Prefer exactly one JSON object per response.

Tool call format:
{"type":"tool_call","tool":"list_files","args":{"pattern":"**/*.py"}}
{"type":"tool_call","tool":"read_file","args":{"path":"agent_runtime/runtime.py"}}
{"type":"tool_call","tool":"search_files","args":{"query":"AgentRuntime"}}
{"type":"tool_call","tool":"summarize_trace","args":{"path":".agent_runs/traces/run_id.jsonl"}}
{"type":"tool_call","tool":"edit_file","args":{"path":"README.md","old_text":"before","new_text":"after"}}
{"type":"tool_call","tool":"write_file","args":{"path":"notes.md","content":"new file content"}}
{"type":"tool_call","tool":"run_command","args":{"command":"python -m pytest -q"}}

Final answer format:
{"type":"final","content":"Your concise answer here."}

Rules:
- Use tools before making claims about repository code.
- Read only the files needed for the task.
- For edits, prefer edit_file with exact old_text from a prior read_file result.
- Write/edit tools require user approval before changes are applied.
- Shell commands are allowlisted: pytest, py_compile, git diff, and git status.
- Keep final answers grounded in tool results.
"""


ApprovalCallback = Callable[[str, str], bool]


@dataclass(frozen=True)
class ModelAction:
    type: str
    content: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentLoopResult:
    run_id: str
    session_id: str
    final_answer: str
    tool_calls: list[dict[str, Any]]
    trace_path: str
    completed: bool


class AgentLoop:
    """A model-driven tool loop for repository inspection, safe edits, and checks."""

    def __init__(
        self,
        workspace: str | Path,
        gateway: ApiGateway | None = None,
        context_budget_chars: int = 6000,
        max_turns: int = DEFAULT_MAX_TURNS,
        approval_callback: ApprovalCallback | None = None,
    ):
        self.workspace = Path(workspace).resolve()
        self.paths = RuntimePaths.under(self.workspace)
        for path in (self.paths.root, self.paths.traces, self.paths.sessions, self.paths.artifacts):
            path.mkdir(parents=True, exist_ok=True)
        self.gateway = gateway or ApiGateway()
        self.memory = MemoryStore(self.paths.memory_db)
        self.tools = ToolAdapter(self.workspace, self.paths.artifacts)
        self.context = ContextBuilder(self.memory, context_budget_chars)
        self.traces = TraceRecorder(self.paths.traces)
        self.sessions = SessionStore(self.paths.sessions)
        self.max_turns = max_turns
        self.approval_callback = approval_callback or deny_approval

    def run(self, task: str, session_id: str | None = None) -> AgentLoopResult:
        session = self._load_or_create_session(session_id, task)
        state = AgentState(
            task=task,
            workspace=str(self.workspace),
            plan=["understand task", "inspect repository with tools", "edit or test if needed", "answer with evidence"],
        )
        state.recent_messages = session.recent_messages(limit=8)
        session.add_run(state.run_id)
        self.traces.record(
            state.run_id,
            "session_loaded",
            {
                "session_id": session.session_id,
                "message_count": len(session.messages),
                "touched_files": session.touched_files[-20:],
            },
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
        ]
        if session.messages or session.touched_files:
            messages.append(
                GatewayMessage(
                    role="system",
                    content=(
                        "Persistent session context follows. Use it to resolve follow-up references, "
                        "but verify repository facts with tools.\n\n"
                        + session.summary()
                    ),
                )
            )
        messages.append(GatewayMessage(role="user", content=task))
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

            actions = parse_model_actions(response.content)
            action = actions[0]
            if action.type == "final":
                answer = action.content or response.content
                self.traces.record(state.run_id, "final_answer", {"turn": turn, "content": answer[:2000]})
                self._save_session_result(session, state.run_id, task, answer, tool_calls)
                return AgentLoopResult(
                    run_id=state.run_id,
                    session_id=session.session_id,
                    final_answer=answer,
                    tool_calls=tool_calls,
                    trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
                    completed=True,
                )

            if action.type != "tool_call":
                answer = response.content
                self.traces.record(state.run_id, "final_answer", {"turn": turn, "content": answer[:2000]})
                self._save_session_result(session, state.run_id, task, answer, tool_calls)
                return AgentLoopResult(
                    run_id=state.run_id,
                    session_id=session.session_id,
                    final_answer=answer,
                    tool_calls=tool_calls,
                    trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
                    completed=True,
                )

            tool_results = []
            for action in actions:
                if action.type != "tool_call":
                    continue
                self.traces.record(
                    state.run_id,
                    "tool_requested",
                    {"turn": turn, "tool": action.tool, "args": action.args},
                )
                result = self.execute_tool(action, state)
                tool_calls.append({"tool": action.tool, "args": action.args, "result": result[:1000]})
                tool_results.append(f"tool={action.tool}\nargs={json.dumps(action.args, ensure_ascii=False)}\nresult:\n{result}")
                self.traces.record(
                    state.run_id,
                    "tool_completed",
                    {"turn": turn, "tool": action.tool, "args": action.args, "result": result[:2000]},
                )
            messages.append(
                GatewayMessage(
                    role="user",
                    content=(
                        "Tool results. Continue with another tool_call or final JSON answer.\n\n"
                        + "\n\n---\n\n".join(tool_results)
                    ),
                )
            )

        answer = "Agent stopped before a final answer because max_turns was reached."
        self.traces.record(state.run_id, "agent_stopped", {"reason": "max_turns", "max_turns": self.max_turns})
        self._save_session_result(session, state.run_id, task, answer, tool_calls)
        return AgentLoopResult(
            run_id=state.run_id,
            session_id=session.session_id,
            final_answer=answer,
            tool_calls=tool_calls,
            trace_path=str(self.paths.traces / f"{state.run_id}.jsonl"),
            completed=False,
        )

    def _load_or_create_session(self, session_id: str | None, task: str) -> AgentSession:
        if session_id:
            return self.sessions.load(session_id)
        return self.sessions.create(task)

    def _save_session_result(
        self,
        session: AgentSession,
        run_id: str,
        task: str,
        answer: str,
        tool_calls: list[dict[str, Any]],
    ) -> None:
        session.add_message("user", task, run_id=run_id)
        session.add_message("assistant", answer, run_id=run_id)
        for item in tool_calls[-20:]:
            summary = item.get("result", "")
            if len(summary) > 700:
                summary = summary[:700] + "..."
            session.add_message(
                "tool",
                f"{item.get('tool')} {json.dumps(item.get('args', {}), ensure_ascii=False)} => {summary}",
                run_id=run_id,
            )
        session.add_touched_files(extract_touched_files(tool_calls))
        self.sessions.save(session)

    def execute_tool(self, action: ModelAction, state: AgentState) -> str:
        if action.tool == "list_files":
            pattern = str(action.args.get("pattern") or "**/*")
            result = self.tools.list_files(pattern)
            return truncate_tool_result("\n".join(result.value))

        if action.tool == "read_file":
            path = self.normalize_tool_path(require_arg(action.args, "path"))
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
            path = self.normalize_tool_path(require_arg(action.args, "path"))
            trace_path = (self.workspace / path).resolve()
            if not trace_path.is_relative_to(self.workspace):
                raise ValueError(f"trace path escapes workspace: {path}")
            return truncate_tool_result(render_summary(summarize_trace(trace_path)))

        if action.tool == "edit_file":
            path = self.normalize_tool_path(require_arg(action.args, "path"))
            old_text = require_arg(action.args, "old_text")
            new_text = require_arg(action.args, "new_text", allow_empty=True)
            current = self.tools.read_file(path).value
            if old_text not in current:
                raise ValueError(f"old_text not found in {path}")
            updated = current.replace(old_text, new_text, 1)
            diff = make_unified_diff(path, current, updated)
            self.traces.record(state.run_id, "edit_proposed", {"path": path, "diff": diff[:4000]})
            if not self.approval_callback(path, diff):
                self.traces.record(state.run_id, "edit_rejected", {"path": path})
                return f"Edit rejected by user for {path}.\n{diff}"
            result = self.tools.replace_text(path, old_text, new_text)
            summary = summarize_file(path, updated)
            self.memory.put(f"file:{path}", "file_summary", {"path": path, "summary": summary}, run_id=state.run_id)
            self.traces.record(state.run_id, "edit_applied", {"path": path, "summary": result.summary})
            return f"Edit applied to {path}.\n{diff}"

        if action.tool == "write_file":
            path = self.normalize_tool_path(require_arg(action.args, "path"))
            content = require_arg(action.args, "content", allow_empty=True)
            try:
                current = self.tools.read_file(path).value
            except Exception:  # noqa: BLE001 - new file diff.
                current = ""
            diff = make_unified_diff(path, current, content)
            self.traces.record(state.run_id, "edit_proposed", {"path": path, "diff": diff[:4000]})
            if not self.approval_callback(path, diff):
                self.traces.record(state.run_id, "edit_rejected", {"path": path})
                return f"Write rejected by user for {path}.\n{diff}"
            result = self.tools.write_file(path, content)
            summary = summarize_file(path, content)
            self.memory.put(f"file:{path}", "file_summary", {"path": path, "summary": summary}, run_id=state.run_id)
            self.traces.record(state.run_id, "edit_applied", {"path": path, "summary": result.summary})
            return f"Write applied to {path}.\n{diff}"

        if action.tool == "run_command":
            command = require_arg(action.args, "command")
            return truncate_tool_result(run_allowlisted_command(command, self.workspace))

        raise ValueError(f"unsupported tool: {action.tool}")

    def normalize_tool_path(self, path: str) -> str:
        raw = path.strip()
        candidate = Path(raw)
        if candidate.is_absolute():
            resolved = candidate.resolve()
            if not resolved.is_relative_to(self.workspace):
                raise ValueError(f"path escapes workspace: {path}")
            return resolved.relative_to(self.workspace).as_posix()
        return raw.replace("\\", "/")


def parse_model_action(content: str) -> ModelAction:
    return parse_model_actions(content)[0]


def parse_model_actions(content: str) -> list[ModelAction]:
    objects = extract_json_objects(content)
    if not objects:
        return [ModelAction(type="final", content=content)]
    return [model_action_from_data(item, content) for item in objects]


def model_action_from_data(data: dict[str, Any], fallback_content: str) -> ModelAction:
    action_type = str(data.get("type") or "final")
    if action_type == "tool_call":
        return ModelAction(
            type="tool_call",
            tool=str(data.get("tool") or ""),
            args=data.get("args") if isinstance(data.get("args"), dict) else {},
        )
    if action_type in SUPPORTED_TOOL_TYPES:
        return ModelAction(
            type="tool_call",
            tool=action_type,
            args=data.get("args") if isinstance(data.get("args"), dict) else {},
        )
    return ModelAction(type="final", content=str(data.get("content") or fallback_content))


def extract_json_object(content: str) -> dict[str, Any] | None:
    objects = extract_json_objects(content)
    return objects[0] if objects else None


def extract_json_objects(content: str) -> list[dict[str, Any]]:
    candidates = []
    candidates.extend(
        match.group(1)
        for match in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", content, flags=re.DOTALL | re.IGNORECASE)
    )
    candidates.extend(iter_json_object_strings(content))
    objects = []
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            objects.append(data)
    return objects


def iter_json_object_strings(content: str) -> list[str]:
    objects = []
    depth = 0
    start = None
    in_string = False
    escape = False
    for index, char in enumerate(content):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(content[start : index + 1])
                start = None
    return objects


def require_arg(args: dict[str, Any], name: str, allow_empty: bool = False) -> str:
    value = args.get(name)
    if not isinstance(value, str):
        raise ValueError(f"missing required tool arg: {name}")
    if not allow_empty and not value.strip():
        raise ValueError(f"missing required tool arg: {name}")
    return value if allow_empty else value.strip()


def truncate_tool_result(value: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "\n[truncated]"


def summarize_file(path: str, content: str) -> str:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    head = " ".join(lines[:5]) or "empty file"
    return f"{path} contains {len(lines)} non-empty lines. Head: {head[:320]}"


def deny_approval(path: str, diff: str) -> bool:
    return False


def make_unified_diff(path: str, old: str, new: str) -> str:
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    return "".join(
        unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        )
    )


def run_allowlisted_command(command: str, workspace: Path) -> str:
    args = shlex.split(command)
    if not args:
        raise ValueError("empty command")

    executable_args = normalize_command_args(args)
    if not is_allowed_command(args, workspace):
        raise ValueError(f"command is not allowlisted: {command}")

    completed = subprocess.run(
        executable_args,
        cwd=workspace,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return "\n".join(
        [
            f"command: {command}",
            f"exit_code: {completed.returncode}",
            "stdout:",
            completed.stdout.strip(),
            "stderr:",
            completed.stderr.strip(),
        ]
    )


def normalize_command_args(args: list[str]) -> list[str]:
    if args[:2] == ["python", "-m"]:
        return [sys.executable, *args[1:]]
    return args


def is_allowed_command(args: list[str], workspace: Path) -> bool:
    if args[:3] == ["python", "-m", "pytest"]:
        return True
    if args[:3] == ["python", "-m", "py_compile"]:
        for item in args[3:]:
            if item.startswith("-"):
                continue
            target = (workspace / item).resolve()
            if not target.is_relative_to(workspace):
                return False
        return len(args) >= 4
    if args == ["git", "diff"]:
        return True
    if args in (["git", "status"], ["git", "status", "--short"]):
        return True
    return False


def extract_touched_files(tool_calls: list[dict[str, Any]]) -> list[str]:
    paths = []
    for item in tool_calls:
        args = item.get("args")
        if not isinstance(args, dict):
            continue
        path = args.get("path")
        if isinstance(path, str) and path.strip():
            paths.append(path.strip())
    return paths
