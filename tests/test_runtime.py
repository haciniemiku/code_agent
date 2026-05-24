from __future__ import annotations

from io import StringIO
from pathlib import Path

from agent_runtime.runtime import AgentRuntime
from agent_runtime.tui import TerminalUI, latest_trace, parse_int, parse_yes_no
from agent_runtime.tools import ToolBoundaryError
from agent_runtime.trace_replay import summarize_trace
from agent_runtime.repo_agent import github_repo_name


def test_runtime_checkpoint_resume(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")

    runtime = AgentRuntime(tmp_path)
    interrupted = runtime.start("生成报告", stop_after_step=1)
    assert not interrupted.completed

    resumed = runtime.resume(interrupted.run_id)
    assert resumed.completed
    assert resumed.artifacts
    assert (tmp_path / "artifacts" / "runtime_report.md").exists()


def test_followup_reuses_memory(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    runtime = AgentRuntime(tmp_path)

    first = runtime.start("首轮")
    second = runtime.start("follow-up")

    assert first.completed
    assert second.completed
    assert "app.py" in second.visited_files


def test_resume_detects_workspace_drift(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("print('v1')\n", encoding="utf-8")
    runtime = AgentRuntime(tmp_path)

    interrupted = runtime.start("resume drift", stop_after_step=0)
    target.write_text("print('v2')\n", encoding="utf-8")
    resumed = runtime.resume(interrupted.run_id)

    assert resumed.completed
    assert any("workspace drift" in decision for decision in resumed.decisions)


def test_tool_boundary_blocks_workspace_escape(tmp_path: Path) -> None:
    runtime = AgentRuntime(tmp_path)

    try:
        runtime.tools.read_file("../outside.py")
    except ToolBoundaryError:
        blocked = True
    else:
        blocked = False

    assert blocked


def test_trace_replay_summarizes_events(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    runtime = AgentRuntime(tmp_path)
    state = runtime.start("trace replay")

    summary = summarize_trace(runtime.paths.traces / f"{state.run_id}.jsonl")

    assert summary["event_count"] > 0
    assert summary["event_types"]["context_build"] >= 1
    assert summary["tool_calls"]["read_file:completed"] == 1


def test_github_repo_name_parses_https_and_ssh() -> None:
    assert github_repo_name("https://github.com/pallets/itsdangerous.git") == "pallets__itsdangerous"
    assert github_repo_name("git@github.com:pallets/itsdangerous.git") == "pallets__itsdangerous"


def test_tui_parses_defaults_and_flags() -> None:
    assert parse_int("", 5) == 5
    assert parse_int("3", 5) == 3
    assert parse_yes_no("", default=True)
    assert parse_yes_no("yes")
    assert not parse_yes_no("n")


def test_tui_finds_latest_trace(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    trace_dir.mkdir()
    first = trace_dir / "first.jsonl"
    second = trace_dir / "second.jsonl"
    first.write_text("{}\n", encoding="utf-8")
    second.write_text("{}\n", encoding="utf-8")

    assert latest_trace(trace_dir) == second
    assert latest_trace(tmp_path / "missing") is None


def test_tui_starts_as_prompt_not_menu() -> None:
    output = StringIO()
    commands = iter(["/exit"])

    TerminalUI(input_fn=lambda prompt: next(commands), output=output).run()

    text = output.getvalue()
    assert "agent-runtime>" not in text
    assert "Type a task, or /help" in text
    assert "1. Run checkpoint/resume demo" not in text
