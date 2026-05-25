from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Callable, TextIO

from .agent_loop import AgentLoop
from .api_gateway import ApiGateway, GatewayConfig
from .demo import ensure_sample_repo
from .eval_runner import evaluate, write_report
from .models import RuntimePaths
from .repo_agent import RepoAgent, clone_github_repo, render_repo_report
from .runtime import AgentRuntime
from .session import SessionStore
from .trace_replay import render_summary, summarize_trace


InputFn = Callable[[str], str]


HELP_LINES = [
    ("/agent <task>", "Run the model-driven coding agent loop"),
    ("/sessions", "List saved agent sessions"),
    ("/resume-session <id>", "Continue a saved agent session"),
    ("/new-session", "Start a fresh agent session"),
    ("/ask <text>", "Ask the configured API gateway"),
    ("/api", "Show API gateway configuration"),
    ("/api select", "Choose API provider interactively"),
    ("/api use <provider>", "Switch provider: auto, deepseek, openai-compatible, mock"),
    ("/run <task>", "Run an explicit task against the current workspace"),
    ("/demo", "Run the checkpoint/resume demo"),
    ("/eval", "Run regression experiments"),
    ("/repo", "Analyze a local repository"),
    ("/github", "Clone and analyze a GitHub repository"),
    ("/trace", "Replay a trace file"),
    ("/traces", "List recent trace files"),
    ("/help", "Show this help"),
    ("/exit", "Quit"),
]

CHAT_REPLIES = {
    "hi",
    "hello",
    "hey",
    "你好",
    "您好",
}

CAPABILITY_PATTERNS = (
    "你在说什么",
    "你是谁",
    "你能做什么",
    "这是啥",
    "什么东西",
    "what are you",
    "what is this",
    "what can you do",
)

TASK_KEYWORDS = (
    "/run",
    "analyze",
    "analyse",
    "summarize",
    "inspect",
    "review",
    "generate",
    "create",
    "run test",
    "trace",
    "checkpoint",
    "repo",
    "repository",
    "this repo",
    "this repository",
    "workspace",
    "codebase",
    "what does this repo",
    "what is this repo",
    "what does this repository",
    "分析",
    "总结",
    "摘要",
    "检查",
    "审查",
    "生成",
    "运行",
    "测试",
    "回放",
    "仓库",
    "这个仓库",
    "项目",
    "这个项目",
    "报告",
    "评测",
    "修复",
    "读取",
)

ACCENTS = {
    "dim": "2",
    "blue": "34",
    "cyan": "36",
    "green": "32",
    "red": "31",
    "yellow": "33",
    "bold": "1",
}


def colorize(text: str, color: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\033[{ACCENTS[color]}m{text}\033[0m"


def clamp_text(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return f"{text[: width - 3]}..."


def boxed_lines(title: str, lines: list[str], width: int) -> list[str]:
    width = max(40, min(width, 96))
    inner_width = width - 4
    border = "+" + "-" * (width - 2) + "+"
    rendered = [border, f"| {clamp_text(title, inner_width).ljust(inner_width)} |"]
    rendered.append("|" + "-" * (width - 2) + "|")
    for line in lines:
        rendered.append(f"| {clamp_text(line, inner_width).ljust(inner_width)} |")
    rendered.append(border)
    return rendered


def format_kv(key: str, value: object) -> str:
    return f"{key.ljust(28)} {value}"


def status_label(text: str, color: str, enabled: bool) -> str:
    return colorize(f"[{text}]", color, enabled)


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


def is_small_talk(command: str) -> bool:
    normalized = command.strip().lower().strip("!.?。！？ ")
    return normalized in CHAT_REPLIES


def is_capability_question(command: str) -> bool:
    normalized = command.strip().lower()
    return any(pattern in normalized for pattern in CAPABILITY_PATTERNS)


def looks_like_workspace_task(command: str) -> bool:
    normalized = command.strip().lower()
    if len(normalized) < 6 and not normalized.startswith("/run"):
        return False
    return any(keyword in normalized for keyword in TASK_KEYWORDS)


class TerminalUI:
    def __init__(self, input_fn: InputFn = input, output: TextIO = sys.stdout):
        self.input = input_fn
        self.output = output
        self.color_enabled = output.isatty() and not os.environ.get("NO_COLOR")
        self.api_gateway = ApiGateway()
        self.agent_session_id: str | None = None

    def run(self) -> None:
        self.show_welcome()

        while True:
            command = self.input(self.prompt_marker()).strip()
            normalized = command.lower()

            try:
                if not command:
                    continue
                if normalized in {"/exit", "exit", "quit", "q"}:
                    self.write("Bye.")
                    return
                if normalized in {"/help", "help", "?"}:
                    self.show_help()
                elif normalized in {"/api", "api"}:
                    self.show_api_config()
                elif normalized in {"/api select", "api select"}:
                    self.select_api_provider()
                elif normalized.startswith("/api use "):
                    self.switch_api_provider(command[9:].strip())
                elif normalized == "/sessions":
                    self.list_sessions()
                elif normalized.startswith("/resume-session "):
                    self.resume_session(command[len("/resume-session ") :].strip())
                elif normalized == "/new-session":
                    self.agent_session_id = None
                    self.write(f"{status_label('session', 'green', self.color_enabled)} next /agent starts a new session.")
                elif normalized.startswith("/agent "):
                    self.run_agent_loop(command[7:].strip())
                elif normalized.startswith("/ask "):
                    self.ask_api(command[5:].strip())
                elif normalized.startswith("/run "):
                    self.run_workspace_task(command[5:].strip())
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
                elif is_small_talk(command):
                    self.chat_with_api(command)
                elif is_capability_question(command):
                    self.chat_with_api(command)
                elif looks_like_workspace_task(command):
                    self.dispatch_plain_task(command)
                elif command.startswith("/"):
                    self.write(
                        f"{status_label('unknown', 'yellow', self.color_enabled)} "
                        f"unknown command. Type /help for available commands."
                    )
                else:
                    if self.api_gateway.config.provider == "mock":
                        self.write(
                            "I did not run the repository agent because that looked like chat, not a task. "
                            "Use /ask after configuring an API provider, or /run <task> for workspace analysis."
                        )
                    else:
                        self.chat_with_api(command)
            except Exception as exc:  # noqa: BLE001 - keep the interactive shell alive.
                self.write("")
                self.write(f"{status_label('error', 'red', self.color_enabled)} {exc}")
            self.write("")

    def show_welcome(self) -> None:
        width = shutil.get_terminal_size((80, 20)).columns
        cwd = clamp_text(str(Path.cwd()), 58)
        lines = [
            "Prompt-driven repo agent runtime",
            "Use /ask for model calls, /run for workspace tasks, /help for commands.",
            f"Workspace: {cwd}",
        ]
        for line in boxed_lines("Agent Runtime", lines, width):
            self.write(colorize(line, "cyan", self.color_enabled))
        self.write("")

    def prompt_marker(self) -> str:
        name = colorize("agent-runtime", "cyan", self.color_enabled)
        cwd = colorize(Path.cwd().name or str(Path.cwd()), "dim", self.color_enabled)
        return f"{name} {cwd}> "

    def show_help(self) -> None:
        width = shutil.get_terminal_size((80, 20)).columns
        lines = [f"{command.ljust(10)} {description}" for command, description in HELP_LINES]
        lines.extend(["", "Plain task-like input can run automatically; /run is the explicit path."])
        for line in boxed_lines("Commands", lines, width):
            self.write(colorize(line, "blue", self.color_enabled))

    def show_api_config(self) -> None:
        self.section("API gateway", "blue")
        for key, value in self.api_gateway.config.redacted_summary().items():
            self.write(format_kv(key, value))
        self.write("")
        self.write("Use /api select or /api use deepseek|openai-compatible|mock|auto to switch provider.")

    def select_api_provider(self) -> None:
        self.section("Choose API provider", "blue")
        self.write("1. auto")
        self.write("2. deepseek")
        self.write("3. openai-compatible")
        self.write("4. mock")
        choice = self.input("Provider [auto]: ").strip().lower()
        provider = {
            "": "auto",
            "1": "auto",
            "auto": "auto",
            "2": "deepseek",
            "deepseek": "deepseek",
            "3": "openai-compatible",
            "openai": "openai-compatible",
            "openai-compatible": "openai-compatible",
            "4": "mock",
            "mock": "mock",
        }.get(choice)
        if provider is None:
            self.write(f"{status_label('unknown', 'yellow', self.color_enabled)} unsupported provider choice.")
            return
        self.switch_api_provider(provider)

    def switch_api_provider(self, provider: str) -> None:
        provider = provider.strip().lower()
        if provider not in {"auto", "deepseek", "openai-compatible", "openai", "openai_compatible", "mock"}:
            self.write(f"{status_label('unknown', 'yellow', self.color_enabled)} unsupported provider: {provider}")
            return
        if provider == "auto":
            self.api_gateway = ApiGateway()
        else:
            self.api_gateway = ApiGateway(GatewayConfig.for_provider(provider))
        self.section("API provider selected", "green")
        for key, value in self.api_gateway.config.redacted_summary().items():
            self.write(format_kv(key, value))

    def ask_api(self, prompt: str, show_status: bool = True) -> None:
        if not prompt:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} /ask needs a prompt.")
            return

        if show_status:
            self.write(f"{status_label('calling', 'yellow', self.color_enabled)} API gateway")
        response = self.api_gateway.ask(prompt)
        self.write("")
        if show_status:
            self.section(f"API response via {response.provider}", "green")
            self.write(format_kv("model", response.model))
            self.write("")
        self.write(response.content)

    def reply_to_chat(self, command: str) -> None:
        self.chat_with_api(command)

    def explain_capabilities(self) -> None:
        self.chat_with_api("你是谁？你能做什么？")

    def chat_with_api(self, prompt: str) -> None:
        if self.api_gateway.config.provider == "mock":
            self.write("API gateway is in mock mode. Configure DeepSeek or use /ask after setting a real provider.")
            return
        self.ask_api(prompt, show_status=False)

    def dispatch_plain_task(self, task: str) -> None:
        if self.api_gateway.config.provider == "mock":
            self.write(
                "That looks like a repository task. Configure an API provider or use /api select, "
                "then try /agent <task>. Use /run <task> only for the fast deterministic scanner."
            )
            return
        self.run_agent_loop(task)

    def run_agent_loop(self, task: str) -> None:
        if not task:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} /agent needs a task.")
            return

        self.write(f"{status_label('agent', 'yellow', self.color_enabled)} model-driven coding loop")
        loop = AgentLoop(Path.cwd(), gateway=self.api_gateway, approval_callback=self.approve_agent_edit)
        result = loop.run(task, session_id=self.agent_session_id)
        self.agent_session_id = result.session_id
        self.write("")
        self.section("Agent completed" if result.completed else "Agent stopped", "green" if result.completed else "yellow")
        self.write(format_kv("run_id", result.run_id))
        self.write(format_kv("session_id", result.session_id))
        self.write(format_kv("tool_calls", len(result.tool_calls)))
        self.write(format_kv("trace", result.trace_path))
        self.write("")
        self.write(result.final_answer)

    def list_sessions(self) -> None:
        store = SessionStore(RuntimePaths.under(Path.cwd()).sessions)
        sessions = store.list_recent(limit=20)
        self.write("")
        if not sessions:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} no saved sessions found.")
            return

        self.section("Recent sessions", "blue")
        for session in sessions:
            marker = "*" if session.session_id == self.agent_session_id else " "
            title = session.title or "(untitled)"
            self.write(
                f"{marker} {session.session_id}  runs={len(session.run_ids)}  "
                f"files={len(session.touched_files)}  {title}"
            )

    def resume_session(self, session_id: str) -> None:
        if not session_id:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} /resume-session needs a session id.")
            return
        store = SessionStore(RuntimePaths.under(Path.cwd()).sessions)
        session = store.load(session_id)
        self.agent_session_id = session.session_id
        self.write(f"{status_label('session', 'green', self.color_enabled)} resumed {session.session_id}")
        if session.title:
            self.write(format_kv("title", session.title))

    def approve_agent_edit(self, path: str, diff: str) -> bool:
        self.write("")
        self.section(f"Proposed edit: {path}", "yellow")
        self.write(diff or "(no diff)")
        return self.prompt_bool("Apply this edit", False)

    def run_demo(self) -> None:
        workspace = self.prompt_path("Workspace", Path.cwd())
        ensure_sample_repo(workspace)

        self.write(f"{status_label('running', 'yellow', self.color_enabled)} checkpoint/resume demo")
        runtime = AgentRuntime(workspace)
        interrupted = runtime.start(
            "Analyze sample_repo, generate a runtime report, and verify checkpoint/resume.",
            stop_after_step=1,
        )
        resumed = runtime.resume(interrupted.run_id)
        follow_up = runtime.start("Follow-up: reuse existing file summaries and regenerate the report.")

        self.write("")
        self.section("Demo completed", "green")
        self.write(format_kv("interrupted_run_id", interrupted.run_id))
        self.write(format_kv("completed_after_interrupt", interrupted.completed))
        self.write(format_kv("completed_after_resume", resumed.completed))
        self.write(format_kv("visited_files", len(resumed.visited_files)))
        self.write(format_kv("follow_up_run_id", follow_up.run_id))
        self.write(format_kv("follow_up_completed", follow_up.completed))
        for artifact in resumed.artifacts:
            self.write(format_kv("artifact", artifact.path))

    def run_experiments(self) -> None:
        trials = self.prompt_int("Trials", 5)
        output_dir = self.prompt_path("Output directory", Path("artifacts"))

        self.write(f"{status_label('running', 'yellow', self.color_enabled)} regression experiments")
        summary = evaluate(trials=trials)
        report_path, json_path = write_report(summary, output_dir)
        metrics = summary.metrics()

        self.write("")
        self.section("Regression experiments completed", "green")
        self.write(format_kv("context_avg_compression", f"{metrics['context']['avg_compression_ratio']:.1%}"))
        self.write(
            format_kv(
                "memory_read_reduction",
                f"{metrics['memory']['avg_repeated_read_reduction']:.1%}",
            )
        )
        self.write(format_kv("resume_success_rate", f"{metrics['resume']['resume_success_rate']:.1%}"))
        self.write(format_kv("tool_boundary_block_rate", f"{metrics['tool_boundary']['blocked_escape_read_rate']:.1%}"))
        self.write(format_kv("report", report_path))
        self.write(format_kv("raw_results", json_path))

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
        if not task:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} /run needs a task.")
            return

        workspace = Path.cwd()
        self.write(f"{status_label('running', 'yellow', self.color_enabled)} task in {workspace}")
        runtime = AgentRuntime(workspace)
        state = runtime.start(task)

        self.write("")
        label = "Task completed" if state.completed else "Task stopped before completion"
        self.section(label, "green" if state.completed else "yellow")
        self.write(format_kv("run_id", state.run_id))
        self.write(format_kv("visited_files", len(state.visited_files)))
        self.write(format_kv("trace", runtime.paths.traces / f"{state.run_id}.jsonl"))
        for artifact in state.artifacts:
            self.write(format_kv("artifact", artifact.path))

    def run_repo_analysis(self, repo_path: Path, task: str, output_path: Path, json_output: Path) -> None:
        agent = RepoAgent(repo_path)
        result = agent.analyze(task)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        json_output.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(render_repo_report(result), encoding="utf-8")
        json_output.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2), encoding="utf-8")

        self.write("")
        self.section("Repository analysis completed", "green")
        self.write(render_repo_report(result))
        self.write(format_kv("json_result", json_output))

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
        traces = sorted(trace_dir.glob("*.jsonl"), key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
        self.write("")
        if not traces:
            self.write(f"{status_label('empty', 'yellow', self.color_enabled)} no trace files found in {trace_dir}")
            return

        self.section(f"Recent traces in {trace_dir}", "blue")
        for path in traces[:20]:
            self.write(f"  {path}")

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

    def section(self, title: str, color: str) -> None:
        label = status_label("done", color, self.color_enabled)
        self.write(f"{label} {colorize(title, color, self.color_enabled)}")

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
