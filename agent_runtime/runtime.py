from __future__ import annotations

from pathlib import Path

from .checkpoint import CheckpointStore
from .context import ContextBuilder
from .memory import MemoryStore
from .models import AgentState, Artifact, RuntimePaths, Step, StepStatus, ToolCall, ToolStatus
from .tools import ToolAdapter
from .trace import TraceRecorder


class AgentRuntime:
    """Minimal runtime controller for long-running repository tasks."""

    DEFAULT_PLAN = [
        "列出仓库文件并建立任务边界",
        "读取候选源文件并写入文件摘要记忆",
        "生成任务产物并记录关键决策",
    ]

    def __init__(self, workspace: str | Path, context_budget_chars: int = 6000):
        self.workspace = Path(workspace).resolve()
        self.paths = RuntimePaths.under(self.workspace)
        for path in (self.paths.root, self.paths.checkpoints, self.paths.traces, self.paths.artifacts):
            path.mkdir(parents=True, exist_ok=True)
        self.memory = MemoryStore(self.paths.memory_db)
        self.checkpoints = CheckpointStore(self.paths.checkpoints, self.workspace)
        self.traces = TraceRecorder(self.paths.traces)
        self.tools = ToolAdapter(self.workspace, self.paths.artifacts)
        self.context = ContextBuilder(self.memory, context_budget_chars)

    def start(self, task: str, max_steps: int = 10, stop_after_step: int | None = None) -> AgentState:
        state = AgentState(task=task, workspace=str(self.workspace), plan=list(self.DEFAULT_PLAN))
        self.traces.record(state.run_id, "run_started", {"task": task})
        return self._run_loop(state, max_steps=max_steps, stop_after_step=stop_after_step)

    def resume(self, run_id: str, max_steps: int = 10) -> AgentState:
        loaded = self.checkpoints.load_latest(run_id)
        if loaded is None:
            raise ValueError(f"no checkpoint found for run_id={run_id}")
        state, checkpoint = loaded
        drift = self.checkpoints.detect_drift(checkpoint)
        self.traces.record(
            state.run_id,
            "resume",
            {"from_step": checkpoint.step_index, "workspace_drift": drift},
            step_index=state.plan_index,
        )
        if drift:
            state.decisions.append(f"Resume 检测到 workspace drift: {', '.join(drift[:6])}")
        return self._run_loop(state, max_steps=max_steps)

    def _run_loop(self, state: AgentState, max_steps: int, stop_after_step: int | None = None) -> AgentState:
        steps_run = 0
        while not state.completed and steps_run < max_steps:
            context = self.context.build(state)
            self.traces.record(
                state.run_id,
                "context_build",
                {
                    "raw_length": context.raw_length,
                    "governed_length": context.governed_length,
                    "memory_hits": context.memory_hits,
                },
                step_index=state.plan_index,
            )

            step = Step(index=state.plan_index, goal=self._current_goal(state), status=StepStatus.RUNNING)
            try:
                self._execute_step(state, step)
                step.complete()
                self.traces.record(
                    state.run_id,
                    "step_completed",
                    {"goal": step.goal, "tool_calls": [call.to_dict() for call in step.tool_calls]},
                    step_index=step.index,
                )
            except Exception as exc:  # noqa: BLE001 - runtime must convert all tool failures into traceable state.
                state.error = str(exc)
                step.fail(str(exc))
                self.traces.record(
                    state.run_id,
                    "step_failed",
                    {"goal": step.goal, "error": str(exc), "tool_calls": [call.to_dict() for call in step.tool_calls]},
                    step_index=step.index,
                )
                break

            state.mark_updated()
            self.checkpoints.save(state, step.index)
            steps_run += 1
            if stop_after_step is not None and step.index >= stop_after_step:
                self.traces.record(state.run_id, "interrupted", {"after_step": step.index}, step_index=step.index)
                break
        return state

    def _execute_step(self, state: AgentState, step: Step) -> None:
        if state.plan_index == 0:
            self._step_list_files(state, step)
        elif state.plan_index == 1:
            self._step_read_and_summarize(state, step)
        else:
            self._step_write_artifact(state, step)

    def _step_list_files(self, state: AgentState, step: Step) -> None:
        result = self.tools.list_files("**/*")
        call = ToolCall(name="list_files", args={"pattern": "**/*"}, result=result.value)
        step.tool_calls.append(call)
        state.pending_actions = [
            {"tool": "read_file", "path": path}
            for path in result.value
            if self._is_candidate_source(path)
        ]
        state.decisions.append(f"候选文件 {len(state.pending_actions)} 个，后续只读取源码/文档类文件。")
        self.memory.put(
            f"plan:{state.run_id}",
            "plan",
            {"items": state.plan, "pending_actions": state.pending_actions},
            run_id=state.run_id,
        )
        state.plan_index += 1

    def _step_read_and_summarize(self, state: AgentState, step: Step) -> None:
        remaining = []
        for action in state.pending_actions:
            path = action["path"]
            memory_key = f"file:{path}"
            remembered = self.memory.get(memory_key)
            if remembered is not None:
                summary = remembered.value.get("summary", "")
                state.visited_files[path] = summary
                step.tool_calls.append(
                    ToolCall(
                        name="read_file",
                        args={"path": path, "memory_key": memory_key},
                        status=ToolStatus.SKIPPED,
                        result={"memory_hit": True, "summary": summary},
                    )
                )
                self.traces.record(state.run_id, "memory_hit", {"key": memory_key, "path": path}, step_index=step.index)
                continue

            try:
                result = self.tools.read_file(path)
            except Exception as exc:  # noqa: BLE001
                step.tool_calls.append(
                    ToolCall(name="read_file", args={"path": path}, status=ToolStatus.FAILED, error=str(exc))
                )
                remaining.append(action)
                continue

            summary = self._summarize_file(path, result.value)
            state.visited_files[path] = summary
            self.memory.put(memory_key, "file_summary", {"path": path, "summary": summary}, run_id=state.run_id)
            step.tool_calls.append(ToolCall(name="read_file", args={"path": path}, result=result.summary))

        state.pending_actions = remaining
        state.decisions.append(f"已沉淀文件摘要 {len(state.visited_files)} 个，用于后续上下文复用。")
        state.plan_index += 1

    def _step_write_artifact(self, state: AgentState, step: Step) -> None:
        lines = [
            "# Repository Runtime Report",
            "",
            f"Task: {state.task}",
            "",
            "## Files",
        ]
        for path, summary in sorted(state.visited_files.items()):
            lines.append(f"- `{path}`: {summary}")
        lines.extend(
            [
                "",
                "## Decisions",
                *[f"- {item}" for item in state.decisions],
            ]
        )
        content = "\n".join(lines)
        result = self.tools.write_artifact("runtime_report.md", content)
        artifact = Artifact(path=result.value, kind="markdown", summary="Repository runtime report")
        state.artifacts.append(artifact)
        step.tool_calls.append(ToolCall(name="write_artifact", args={"name": "runtime_report.md"}, result=result.summary))
        self.memory.put(
            f"artifact:{artifact.id}",
            "artifact",
            {"path": artifact.path, "summary": artifact.summary},
            run_id=state.run_id,
        )
        state.completed = True
        state.plan_index += 1

    def _current_goal(self, state: AgentState) -> str:
        if state.plan_index < len(state.plan):
            return state.plan[state.plan_index]
        return "完成任务"

    @staticmethod
    def _is_candidate_source(path: str) -> bool:
        suffixes = (".py", ".md", ".toml", ".json", ".yaml", ".yml", ".txt")
        return path.endswith(suffixes)

    @staticmethod
    def _summarize_file(path: str, content: str) -> str:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        head = " ".join(lines[:5])
        if not head:
            head = "empty file"
        return f"{path} contains {len(lines)} non-empty lines. Head: {head[:320]}"
