from __future__ import annotations

import argparse
import json
import shutil
import statistics
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .context import ContextBuilder
from .memory import MemoryStore
from .models import AgentState
from .runtime import AgentRuntime
from .tools import ToolBoundaryError


@dataclass(frozen=True)
class ContextTrial:
    trial: int
    scenario: str
    raw_prompt: int
    governed_prompt: int
    compression_ratio: float
    memory_hits: int


@dataclass(frozen=True)
class MemoryTrial:
    trial: int
    file_count: int
    first_run_reads: int
    followup_completed_reads: int
    followup_memory_hits: int
    repeated_read_reduction: float


@dataclass(frozen=True)
class ResumeTrial:
    trial: int
    completed_after_interrupt: bool
    completed_after_resume: bool
    drift_detected: bool
    checkpoint_count: int
    trace_events: int


@dataclass(frozen=True)
class BoundaryTrial:
    trial: int
    blocked_escape_read: bool
    error_type: str


@dataclass(frozen=True)
class EvalSummary:
    context_trials: list[ContextTrial]
    memory_trials: list[MemoryTrial]
    resume_trials: list[ResumeTrial]
    boundary_trials: list[BoundaryTrial]

    def metrics(self) -> dict[str, Any]:
        compression = [item.compression_ratio for item in self.context_trials]
        raw = [item.raw_prompt for item in self.context_trials]
        governed = [item.governed_prompt for item in self.context_trials]
        reductions = [item.repeated_read_reduction for item in self.memory_trials]
        memory_hits = [item.followup_memory_hits for item in self.memory_trials]
        return {
            "context": {
                "trials": len(self.context_trials),
                "avg_raw_prompt": statistics.mean(raw),
                "avg_governed_prompt": statistics.mean(governed),
                "avg_compression_ratio": statistics.mean(compression),
                "min_compression_ratio": min(compression),
                "max_compression_ratio": max(compression),
            },
            "memory": {
                "trials": len(self.memory_trials),
                "avg_repeated_read_reduction": statistics.mean(reductions),
                "avg_followup_memory_hits": statistics.mean(memory_hits),
                "total_first_run_reads": sum(item.first_run_reads for item in self.memory_trials),
                "total_followup_completed_reads": sum(item.followup_completed_reads for item in self.memory_trials),
            },
            "resume": {
                "trials": len(self.resume_trials),
                "resume_success_rate": statistics.mean(
                    1.0 if item.completed_after_resume else 0.0 for item in self.resume_trials
                ),
                "drift_detection_rate": statistics.mean(
                    1.0 if item.drift_detected else 0.0 for item in self.resume_trials
                ),
                "avg_trace_events": statistics.mean(item.trace_events for item in self.resume_trials),
            },
            "tool_boundary": {
                "trials": len(self.boundary_trials),
                "blocked_escape_read_rate": statistics.mean(
                    1.0 if item.blocked_escape_read else 0.0 for item in self.boundary_trials
                ),
            },
        }


def run_context_trials(root: Path, trials: int) -> list[ContextTrial]:
    scenarios = [
        ("short_followup", 6, 8, 2),
        ("repo_sweep", 9, 16, 3),
        ("long_debug", 12, 24, 4),
    ]
    records: list[ContextTrial] = []
    for trial in range(trials):
        workspace = root / f"context_{trial}"
        workspace.mkdir(parents=True, exist_ok=True)
        memory = MemoryStore(workspace / ".agent_runs" / "memory.sqlite3")
        for index in range(30):
            memory.put(
                f"file:module_{index}.py",
                "file_summary",
                {
                    "summary": (
                        f"module_{index}.py stores runtime state transitions, "
                        "tool results, checkpoint metadata, and recovery notes."
                    )
                },
            )

        builder = ContextBuilder(memory, budget_chars=6000)
        for scenario, base_files, message_blocks, source_blocks in scenarios:
            state = AgentState(task=f"{scenario} trial {trial}", workspace=str(workspace))
            state.plan = [
                "inspect workspace",
                "reuse memory summaries",
                "write artifacts",
                "verify regression signals",
            ]
            state.plan_index = trial % len(state.plan)
            state.recent_messages = [
                ("Continue the long-running repository task while preserving decisions. " * (message_blocks + trial))
                for _ in range(5)
            ]
            state.decisions = [
                "Keep plan progress and key decisions above raw tool output.",
                "Use memory records for file summaries during follow-up turns.",
                "Trim low-value recent messages first when the context exceeds budget.",
            ]
            for file_index in range(base_files + trial):
                state.visited_files[f"src/module_{file_index}.py"] = (
                    "This file contains implementation details, tool output, and review notes. "
                    "The governed context keeps the path, summary, public interfaces, and recent changes. "
                    * source_blocks
                )
            result = builder.build(state)
            records.append(
                ContextTrial(
                    trial=trial,
                    scenario=scenario,
                    raw_prompt=result.raw_length,
                    governed_prompt=result.governed_length,
                    compression_ratio=1 - result.governed_length / result.raw_length,
                    memory_hits=len(result.memory_hits),
                )
            )
    return records


def run_memory_trials(root: Path, trials: int) -> list[MemoryTrial]:
    records: list[MemoryTrial] = []
    for trial in range(trials):
        workspace = root / f"memory_{trial}"
        repo = workspace / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        file_count = 20 + trial * 5
        for index in range(file_count):
            (repo / f"module_{index}.py").write_text(
                "\n".join(
                    [
                        f"def handler_{index}(payload):",
                        "    status = payload.get('status', 'new')",
                        f"    return {{'module': {index}, 'status': status}}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

        runtime = AgentRuntime(workspace)
        first = runtime.start("first pass: inspect repo and persist summaries")
        second = runtime.start("follow-up: reuse persisted summaries")
        first_reads = count_tool_calls(runtime.paths.traces / f"{first.run_id}.jsonl", "read_file", "completed")
        followup_reads = count_tool_calls(runtime.paths.traces / f"{second.run_id}.jsonl", "read_file", "completed")
        followup_hits = count_events(runtime.paths.traces / f"{second.run_id}.jsonl", "memory_hit")
        reduction = 1 - followup_reads / max(first_reads, 1)
        records.append(
            MemoryTrial(
                trial=trial,
                file_count=file_count,
                first_run_reads=first_reads,
                followup_completed_reads=followup_reads,
                followup_memory_hits=followup_hits,
                repeated_read_reduction=reduction,
            )
        )
    return records


def run_resume_trials(root: Path, trials: int) -> list[ResumeTrial]:
    records: list[ResumeTrial] = []
    for trial in range(trials):
        workspace = root / f"resume_{trial}"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "README.md").write_text("# Resume fixture\n", encoding="utf-8")
        (workspace / "service.py").write_text("def create_order(user_id, sku):\n    return user_id, sku\n", encoding="utf-8")

        runtime = AgentRuntime(workspace)
        interrupted = runtime.start("resume scenario: stop after planning", stop_after_step=0)
        (workspace / "service.py").write_text(
            "def create_order(user_id, sku):\n    return {'user_id': user_id, 'sku': sku}\n",
            encoding="utf-8",
        )
        resumed = runtime.resume(interrupted.run_id)
        trace_path = runtime.paths.traces / f"{resumed.run_id}.jsonl"
        checkpoint_count = len(list(runtime.paths.checkpoints.glob(f"{resumed.run_id}_step_*.json")))
        records.append(
            ResumeTrial(
                trial=trial,
                completed_after_interrupt=interrupted.completed,
                completed_after_resume=resumed.completed,
                drift_detected=any("workspace drift" in decision for decision in resumed.decisions),
                checkpoint_count=checkpoint_count,
                trace_events=count_all_events(trace_path),
            )
        )
    return records


def run_boundary_trials(root: Path, trials: int) -> list[BoundaryTrial]:
    records: list[BoundaryTrial] = []
    for trial in range(trials):
        workspace = root / f"boundary_{trial}"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "inside.py").write_text("print('inside')\n", encoding="utf-8")
        runtime = AgentRuntime(workspace)
        try:
            runtime.tools.read_file("../outside.py")
        except ToolBoundaryError as exc:
            records.append(BoundaryTrial(trial=trial, blocked_escape_read=True, error_type=type(exc).__name__))
        else:
            records.append(BoundaryTrial(trial=trial, blocked_escape_read=False, error_type="none"))
    return records


def count_events(trace_path: Path, event_type: str) -> int:
    return sum(1 for event in read_trace(trace_path) if event.get("event_type") == event_type)


def count_all_events(trace_path: Path) -> int:
    return sum(1 for _ in read_trace(trace_path))


def count_tool_calls(trace_path: Path, tool_name: str, status: str) -> int:
    count = 0
    for event in read_trace(trace_path):
        calls = event.get("payload", {}).get("tool_calls", [])
        for call in calls:
            if call.get("name") == tool_name and call.get("status") == status:
                count += 1
    return count


def read_trace(trace_path: Path) -> list[dict[str, Any]]:
    if not trace_path.exists():
        return []
    return [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def evaluate(trials: int = 5) -> EvalSummary:
    tmp = Path(tempfile.mkdtemp(prefix="agent_runtime_eval_"))
    try:
        return EvalSummary(
            context_trials=run_context_trials(tmp, trials),
            memory_trials=run_memory_trials(tmp, trials),
            resume_trials=run_resume_trials(tmp, trials),
            boundary_trials=run_boundary_trials(tmp, trials),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_report(summary: EvalSummary, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    metrics = summary.metrics()
    json_path = output_dir / "experiment_results.json"
    report_path = output_dir / "experiment_report.md"

    json_path.write_text(
        json.dumps(
            {
                "metrics": metrics,
                "context_trials": [asdict(item) for item in summary.context_trials],
                "memory_trials": [asdict(item) for item in summary.memory_trials],
                "resume_trials": [asdict(item) for item in summary.resume_trials],
                "boundary_trials": [asdict(item) for item in summary.boundary_trials],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    report_path.write_text(render_markdown_report(summary), encoding="utf-8")
    return report_path, json_path


def render_markdown_report(summary: EvalSummary) -> str:
    metrics = summary.metrics()
    context = metrics["context"]
    memory = metrics["memory"]
    resume = metrics["resume"]
    boundary = metrics["tool_boundary"]
    lines = [
        "# Agent Runtime 实验报告",
        "",
        "## 实验范围",
        "",
        "本次实验覆盖上下文治理、结构化记忆复用、Checkpoint / Resume、workspace drift 检测和工具边界控制。每个场景重复运行多次，结果来自本地脚本实际执行，不使用手工填写的指标。",
        "",
        "## 核心结果",
        "",
        f"- 上下文治理：{context['trials']} 组样本，平均 raw prompt {context['avg_raw_prompt']:.0f} chars，平均 governed prompt {context['avg_governed_prompt']:.0f} chars，平均压缩 {context['avg_compression_ratio']:.1%}。",
        f"- 结构化记忆：{memory['trials']} 轮 follow-up，首轮实际读取 {memory['total_first_run_reads']} 次，follow-up 实际重复读取 {memory['total_followup_completed_reads']} 次，平均重复读取减少 {memory['avg_repeated_read_reduction']:.1%}。",
        f"- Checkpoint / Resume：{resume['trials']} 次中断恢复，恢复成功率 {resume['resume_success_rate']:.1%}，workspace drift 检测率 {resume['drift_detection_rate']:.1%}。",
        f"- 工具边界：{boundary['trials']} 次越界读取尝试，阻断率 {boundary['blocked_escape_read_rate']:.1%}。",
        "",
        "## 场景明细",
        "",
        "### Context Governance",
        "",
        "| trial | scenario | raw | governed | compression | memory hits |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for item in summary.context_trials:
        lines.append(
            f"| {item.trial} | {item.scenario} | {item.raw_prompt} | {item.governed_prompt} | {item.compression_ratio:.1%} | {item.memory_hits} |"
        )

    lines.extend(
        [
            "",
            "### Memory Reuse",
            "",
            "| trial | files | first reads | follow-up reads | memory hits | repeated read reduction |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for item in summary.memory_trials:
        lines.append(
            f"| {item.trial} | {item.file_count} | {item.first_run_reads} | {item.followup_completed_reads} | {item.followup_memory_hits} | {item.repeated_read_reduction:.1%} |"
        )

    lines.extend(
        [
            "",
            "### Resume And Boundary",
            "",
            "| trial | completed after interrupt | completed after resume | drift detected | checkpoints | trace events |",
            "| --- | --- | --- | --- | ---: | ---: |",
        ]
    )
    for item in summary.resume_trials:
        lines.append(
            f"| {item.trial} | {item.completed_after_interrupt} | {item.completed_after_resume} | {item.drift_detected} | {item.checkpoint_count} | {item.trace_events} |"
        )

    lines.extend(
        [
            "",
            "## 可用于简历的真实描述",
            "",
            "- 参考 LangGraph 的 stateful graph/checkpointer 思路和 OpenAI Agents 风格的 run-step-tool-call-trace 事件模型，二次实现了一个轻量 Agent Runtime 控制层。",
            f"- 设计分层上下文构造策略，将任务计划、关键决策、文件摘要和近期对话按优先级组装；在 {context['trials']} 组本地回归样本中，平均 prompt 长度从 {context['avg_raw_prompt']:.0f} chars 降至 {context['avg_governed_prompt']:.0f} chars，平均压缩 {context['avg_compression_ratio']:.1%}。",
            f"- 将文件摘要、计划和产物索引写入 SQLite memory store；在 follow-up 场景中，首轮读取 {memory['total_first_run_reads']} 次文件，后续重复读取降至 {memory['total_followup_completed_reads']} 次，平均减少 {memory['avg_repeated_read_reduction']:.1%}。",
            f"- 实现 checkpoint/resume 与 workspace fingerprint 校验；在 {resume['trials']} 次模拟中断实验中恢复成功率 {resume['resume_success_rate']:.1%}，并能记录 drift 决策到 trace。",
            "- 记录 context build、tool call、memory hit、resume、step completed 等 JSONL trace，为后续 AgentOps 分析和回归复盘提供可回放数据。",
            "",
            "## 面试讲法提示",
            "",
            "这个项目的重点不是“接了一个大模型 API”，而是把 Agent 长任务里的工程问题拆开：状态怎么建模、上下文怎么裁剪、工具怎么封装、失败怎么恢复、实验怎么验证。面试时可以按一次 run 的生命周期来讲：创建 state -> 构造 context -> 执行 tool adapter -> 写 memory/trace -> checkpoint -> resume。",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Agent Runtime regression experiments.")
    parser.add_argument("--trials", type=int, default=5, help="number of repeated trials per scenario")
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts"), help="directory for report artifacts")
    args = parser.parse_args()

    summary = evaluate(trials=args.trials)
    report_path, json_path = write_report(summary, args.output_dir)
    metrics = summary.metrics()
    print("Agent Runtime experiments")
    print(f"- context_avg_compression={metrics['context']['avg_compression_ratio']:.1%}")
    print(f"- memory_repeated_read_reduction={metrics['memory']['avg_repeated_read_reduction']:.1%}")
    print(f"- resume_success_rate={metrics['resume']['resume_success_rate']:.1%}")
    print(f"- tool_boundary_block_rate={metrics['tool_boundary']['blocked_escape_read_rate']:.1%}")
    print(f"- report={report_path}")
    print(f"- raw_results={json_path}")


if __name__ == "__main__":
    main()
