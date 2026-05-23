from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .runtime import AgentRuntime
from .trace_replay import summarize_trace


@dataclass(frozen=True)
class RepoAgentResult:
    repo_path: str
    first_run_id: str
    followup_run_id: str | None
    source_files_seen: int
    first_run_reads: int
    followup_reads: int
    followup_memory_hits: int
    repeated_read_reduction: float
    avg_raw_prompt: float
    avg_governed_prompt: float
    context_compression: float
    first_artifacts: list[str]
    followup_artifacts: list[str]


class RepoAgent:
    """Repo-oriented wrapper over AgentRuntime."""

    def __init__(self, repo_path: str | Path, context_budget_chars: int = 6000):
        self.repo_path = Path(repo_path).resolve()
        self.runtime = AgentRuntime(self.repo_path, context_budget_chars=context_budget_chars)

    def analyze(self, task: str, run_followup: bool = True) -> RepoAgentResult:
        first = self.runtime.start(f"Repo Agent first pass: {task}")
        first_trace = summarize_trace(self.runtime.paths.traces / f"{first.run_id}.jsonl")
        first_reads = count_tool_status(first_trace, "read_file:completed")

        followup = None
        followup_trace: dict[str, Any] | None = None
        followup_reads = 0
        followup_memory_hits = 0
        if run_followup:
            followup = self.runtime.start(f"Repo Agent follow-up with memory reuse: {task}")
            followup_trace = summarize_trace(self.runtime.paths.traces / f"{followup.run_id}.jsonl")
            followup_reads = count_tool_status(followup_trace, "read_file:completed")
            followup_memory_hits = int(followup_trace["memory_hits"])

        context_lengths = list(first_trace["context_lengths"])
        if followup_trace is not None:
            context_lengths.extend(followup_trace["context_lengths"])
        avg_raw, avg_governed, compression = summarize_context_lengths(context_lengths)

        return RepoAgentResult(
            repo_path=str(self.repo_path),
            first_run_id=first.run_id,
            followup_run_id=followup.run_id if followup else None,
            source_files_seen=len(first.visited_files),
            first_run_reads=first_reads,
            followup_reads=followup_reads,
            followup_memory_hits=followup_memory_hits,
            repeated_read_reduction=1 - followup_reads / max(first_reads, 1),
            avg_raw_prompt=avg_raw,
            avg_governed_prompt=avg_governed,
            context_compression=compression,
            first_artifacts=[artifact.path for artifact in first.artifacts],
            followup_artifacts=[artifact.path for artifact in followup.artifacts] if followup else [],
        )


def clone_github_repo(repo_url: str, destination_root: Path, force: bool = False) -> Path:
    destination_root.mkdir(parents=True, exist_ok=True)
    repo_name = github_repo_name(repo_url)
    destination = destination_root / repo_name
    if destination.exists():
        if force:
            shutil_rmtree(destination)
        else:
            return destination

    subprocess.run(
        ["git", "clone", "--depth", "1", repo_url, str(destination)],
        check=True,
        text=True,
        capture_output=True,
    )
    return destination


def github_repo_name(repo_url: str) -> str:
    match = re.search(r"github\.com[:/](?P<owner>[^/]+)/(?P<repo>[^/.]+)(?:\.git)?/?$", repo_url)
    if not match:
        raise ValueError(f"not a supported GitHub repository URL: {repo_url}")
    return f"{match.group('owner')}__{match.group('repo')}"


def shutil_rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def count_tool_status(trace_summary: dict[str, Any], key: str) -> int:
    return int(trace_summary.get("tool_calls", {}).get(key, 0))


def summarize_context_lengths(items: list[dict[str, Any]]) -> tuple[float, float, float]:
    if not items:
        return 0.0, 0.0, 0.0
    raw_values = [int(item["raw_length"] or 0) for item in items]
    governed_values = [int(item["governed_length"] or 0) for item in items]
    avg_raw = sum(raw_values) / len(raw_values)
    avg_governed = sum(governed_values) / len(governed_values)
    compression = 1 - avg_governed / max(avg_raw, 1)
    return avg_raw, avg_governed, compression


def render_repo_report(result: RepoAgentResult) -> str:
    artifacts = list(dict.fromkeys(result.first_artifacts + result.followup_artifacts))
    return "\n".join(
        [
            "# Repo Agent Analysis Report",
            "",
            f"- Repo: `{result.repo_path}`",
            f"- First run: `{result.first_run_id}`",
            f"- Follow-up run: `{result.followup_run_id}`",
            f"- Source files summarized: {result.source_files_seen}",
            f"- First-pass file reads: {result.first_run_reads}",
            f"- Follow-up repeated file reads: {result.followup_reads}",
            f"- Follow-up memory hits: {result.followup_memory_hits}",
            f"- Repeated read reduction: {result.repeated_read_reduction:.1%}",
            f"- Avg raw prompt: {result.avg_raw_prompt:.0f} chars",
            f"- Avg governed prompt: {result.avg_governed_prompt:.0f} chars",
            f"- Context compression: {result.context_compression:.1%}",
            "",
            "## Artifacts",
            "",
            *[f"- {path}" for path in artifacts],
            "",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Repo Agent on a real repository path.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo-path", type=Path, help="path to a local git repository")
    source.add_argument("--repo-url", help="GitHub repository URL to shallow-clone before analysis")
    parser.add_argument("--clone-dir", type=Path, default=Path("real_repos"), help="where GitHub repos are cloned")
    parser.add_argument("--force-clone", action="store_true", help="delete and re-clone the target repo")
    parser.add_argument("--task", default="summarize repository structure and runtime-relevant files")
    parser.add_argument("--output", type=Path, default=Path("artifacts/repo_agent_report.md"))
    parser.add_argument("--json-output", type=Path, default=Path("artifacts/repo_agent_result.json"))
    args = parser.parse_args()

    repo_path = args.repo_path
    if args.repo_url:
        repo_path = clone_github_repo(args.repo_url, args.clone_dir, force=args.force_clone)

    agent = RepoAgent(repo_path)
    result = agent.analyze(args.task)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_repo_report(result), encoding="utf-8")
    args.json_output.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2), encoding="utf-8")
    print(render_repo_report(result))
    print(f"json_result={args.json_output}")


if __name__ == "__main__":
    main()
