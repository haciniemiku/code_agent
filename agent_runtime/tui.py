from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Callable, TextIO

from .demo import ensure_sample_repo
from .eval_runner import evaluate, write_report
from .repo_agent import RepoAgent, clone_github_repo, render_repo_report
from .runtime import AgentRuntime
from .trace_replay import render_summary, summarize_trace


InputFn = Callable[[str], str]


HELP_LINES = [
    "Commands:",
    "  /demo          run the checkpoint/resume demo",
    "  /eval          run regression experiments",
    "  /repo          analyze a local repository",
    "  /github        clone and analyze a GitHub repository",
    "  /trace         replay a trace file",
    "  /traces        list recent trace files",
    "  /help          show this help",
    "  /exit          quit",
    "",
    "You can also type a plain task and it will run against the current workspace.",
]


def parse_int(value: str, default: int) -> int:
    value = value.strip()
    if not value:
        return default
    return int(value)


def parse_yes_no(value: str, default: bool = False) -> bool:
    value = value.strip().lower()
    if not value:
        return default
    return value in {"y", "yes", "1", "true", "t"}


def latest_trace(trace_dir: Path) -> Path | None:
    if not trace_dir.exists():
        return None
    traces = sorted(trace_dir.glob("*.jsonl"), key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
    return traces[0] if traces else None


class TerminalUI:
    def __init__(self, input_fn: InputFn = input, output: TextIO = sys.stdout):
        self.input = input_fn
        self.output = output

    def run(self) -> None:
        self.write("Agent Runtime")
        self.write("Type a task, or /help for commands. Use /exit to quit.")
        self.write("")

        while True:
            command = self.input("agent-runtime> ").strip()
            normalized = command.lower()

            try:
                if not command:
                    continue
                if normalized in {"/exit", "exit", "quit", "q"}:
                    self.write("Bye.")
                    return
                if normalized in {"/help", "help", "?"}:
                    self.show_help()
                elif normalized in {"/demo", "demo"}:
                    self.run_demo()
                elif normalized in {"/eval", "eval", "experiments"}:
                    self.run_experiments()
                elif normalized in {"/repo", "repo"}:
                    self.analyze_local_repo()
                elif normalized in {"/github", "github", "clone"}:
                    self.analyze_github_repo()
                elif normalized in {"/trace", "trace"}:
                    self.replay_trace()
                elif normalized in {"/traces", "traces"}:
                    self.list_traces()
                elif "github.com" in command:
                    self.analyze_github_repo(command)
                else:
                    self.run_workspace_task(command)
            except Exception as exc:  # noqa: BLE001 - keep the interactive shell alive.
                self.write("")
                self.write(f"Error: {exc}")
            self.write("")

    def show_help(self) -> None:
        for line in HELP_LINES:
            self.write(line)

    def run_demo(self) -> None:
        workspace = self.prompt_path("Workspace", Path.cwd())
        ensure_sample_repo(workspace)

        runtime = AgentRuntime(workspace)
        interrupted = runtime.start(
            "Analyze sample_repo, generate a runtime report, and verify checkpoint/resume.",
            stop_after_step=1,
        )
        resumed = runtime.resume(interrupted.run_id)
        follow_up = runtime.start("Follow-up: reuse existing file summaries and regenerate the report.")

        self.write("")
        self.write("Demo completed")
        self.write(f"- interrupted_run_id={interrupted.run_id}")
        self.write(f"- completed_after_interrupt={interrupted.completed}")
        self.write(f"- completed_after_resume={resumed.completed}")
        self.write(f"- visited_files={len(resumed.visited_files)}")
        self.write(f"- follow_up_run_id={follow_up.run_id}")
        self.write(f"- follow_up_completed={follow_up.completed}")
        for artifact in resumed.artifacts:
            self.write(f"- artifact={artifact.path}")

    def run_experiments(self) -> None:
        trials = self.prompt_int("Trials", 5)
        output_dir = self.prompt_path("Output directory", Path("artifacts"))

        summary = evaluate(trials=trials)
        report_path, json_path = write_report(summary, output_dir)
        metrics = summary.metrics()

        self.write("")
        self.write("Regression experiments completed")
        self.write(f"- context_avg_compression={metrics['context']['avg_compression_ratio']:.1%}")
        self.write(f"- memory_repeated_read_reduction={metrics['memory']['avg_repeated_read_reduction']:.1%}")
        self.write(f"- resume_success_rate={metrics['resume']['resume_success_rate']:.1%}")
        self.write(f"- tool_boundary_block_rate={metrics['tool_boundary']['blocked_escape_read_rate']:.1%}")
        self.write(f"- report={report_path}")
        self.write(f"- raw_results={json_path}")

    def analyze_local_repo(self) -> None:
        repo_path = self.prompt_path("Repository path", Path.cwd())
        task = self.prompt_text("Task", "summarize repository structure and runtime-relevant files")
        output_path = self.prompt_path("Markdown output", Path("artifacts/repo_agent_report.md"))
        json_output = self.prompt_path("JSON output", Path("artifacts/repo_agent_result.json"))

        self.run_repo_analysis(repo_path, task, output_path, json_output)

    def analyze_github_repo(self, repo_url: str = "") -> None:
        repo_url = repo_url.strip() or self.prompt("GitHub repository URL").strip()
        if not repo_url:
            self.write("Canceled: repository URL is required.")
            return

        clone_dir = self.prompt_path("Clone directory", Path("real_repos"))
        force_clone = self.prompt_bool("Force re-clone", False)
        task = self.prompt_text("Task", "summarize repository structure and runtime-relevant files")
        output_path = self.prompt_path("Markdown output", Path("artifacts/repo_agent_report.md"))
        json_output = self.prompt_path("JSON output", Path("artifacts/repo_agent_result.json"))

        repo_path = clone_github_repo(repo_url, clone_dir, force=force_clone)
        self.run_repo_analysis(repo_path, task, output_path, json_output)

    def run_workspace_task(self, task: str) -> None:
        workspace = Path.cwd()
        self.write(f"Running task in {workspace}")
        runtime = AgentRuntime(workspace)
        state = runtime.start(task)

        self.write("")
        self.write("Task completed" if state.completed else "Task stopped before completion")
        self.write(f"- run_id={state.run_id}")
        self.write(f"- visited_files={len(state.visited_files)}")
        self.write(f"- trace={runtime.paths.traces / f'{state.run_id}.jsonl'}")
        for artifact in state.artifacts:
            self.write(f"- artifact={artifact.path}")

    def run_repo_analysis(self, repo_path: Path, task: str, output_path: Path, json_output: Path) -> None:
        agent = RepoAgent(repo_path)
        result = agent.analyze(task)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        json_output.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(render_repo_report(result), encoding="utf-8")
        json_output.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2), encoding="utf-8")

        self.write("")
        self.write("Repository analysis completed")
        self.write(render_repo_report(result))
        self.write(f"json_result={json_output}")

    def replay_trace(self) -> None:
        default = latest_trace(Path(".agent_runs/traces"))
        if default is None:
            trace_path = self.prompt_path("Trace path", Path(".agent_runs/traces/<run_id>.jsonl"))
        else:
            trace_path = self.prompt_path("Trace path", default)
        emit_json = self.prompt_bool("Print JSON", False)

        summary = summarize_trace(trace_path)
        self.write("")
        if emit_json:
            self.write(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            self.write(render_summary(summary))

    def list_traces(self) -> None:
        trace_dir = self.prompt_path("Trace directory", Path(".agent_runs/traces"))
        traces = sorted(trace_dir.glob("*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)
        self.write("")
        if not traces:
            self.write(f"No trace files found in {trace_dir}.")
            return

        self.write(f"Recent traces in {trace_dir}:")
        for path in traces[:20]:
            self.write(f"- {path}")

    def prompt(self, label: str) -> str:
        return self.input(f"{label}: ")

    def prompt_text(self, label: str, default: str) -> str:
        value = self.input(f"{label} [{default}]: ").strip()
        return value or default

    def prompt_path(self, label: str, default: Path) -> Path:
        value = self.input(f"{label} [{default}]: ").strip()
        return Path(value or default).expanduser()

    def prompt_int(self, label: str, default: int) -> int:
        return parse_int(self.input(f"{label} [{default}]: "), default)

    def prompt_bool(self, label: str, default: bool) -> bool:
        suffix = "Y/n" if default else "y/N"
        return parse_yes_no(self.input(f"{label} [{suffix}]: "), default)

    def write(self, text: str = "", end: str = "\n") -> None:
        self.output.write(f"{text}{end}")
        self.output.flush()


def main() -> None:
    try:
        TerminalUI().run()
    except KeyboardInterrupt:
        print(f"{os.linesep}Bye.")


if __name__ == "__main__":
    main()
