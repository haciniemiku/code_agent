from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

from agent_runtime.agent_loop import AgentLoop, parse_model_action, parse_model_actions, run_allowlisted_command
from agent_runtime.api_gateway import GatewayConfig, GatewayMessage, GatewayResponse
from agent_runtime.trace_replay import summarize_trace
from agent_runtime.tui import TerminalUI


class ScriptedGateway:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.calls: list[list[GatewayMessage]] = []
        self.config = GatewayConfig(provider="mock", model="scripted")

    def complete(self, messages: list[GatewayMessage]) -> GatewayResponse:
        self.calls.append(list(messages))
        content = self.responses.pop(0)
        return GatewayResponse(provider="mock", model="scripted", content=content, raw={})

    def ask(self, prompt: str) -> GatewayResponse:
        return GatewayResponse(provider="mock", model="scripted", content=f"asked: {prompt}", raw={})


def test_parse_model_action_reads_fenced_tool_call() -> None:
    action = parse_model_action(
        """
        ```json
        {"type":"tool_call","tool":"read_file","args":{"path":"README.md"}}
        ```
        """
    )

    assert action.type == "tool_call"
    assert action.tool == "read_file"
    assert action.args == {"path": "README.md"}


def test_parse_model_actions_reads_multiple_json_objects() -> None:
    actions = parse_model_actions(
        "\n".join(
            [
                '{"type":"tool_call","tool":"read_file","args":{"path":"AGENTS.md"}}',
                '{"type":"tool_call","tool":"read_file","args":{"path":"README.md"}}',
                '{"type":"tool_call","tool":"read_file","args":{"path":"plan.md"}}',
            ]
        )
    )

    assert [action.tool for action in actions] == ["read_file", "read_file", "read_file"]
    assert [action.args["path"] for action in actions] == ["AGENTS.md", "README.md", "plan.md"]


def test_parse_model_actions_reads_deepseek_dsml_tool_calls() -> None:
    actions = parse_model_actions(
        """
        让我先查看关键文件。
        <｜｜DSML｜｜tool_calls>
        {"type":"read_file","args":{"path":"D:/repo/README.md"}}
        {"type":"read_file","args":{"path":"D:/repo/AGENTS.md"}}
        </｜｜DSML｜｜tool_calls>
        """
    )

    assert [action.type for action in actions] == ["tool_call", "tool_call"]
    assert [action.tool for action in actions] == ["read_file", "read_file"]


def test_agent_loop_runs_model_driven_tools(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n\nHello runtime.\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            json.dumps({"type": "tool_call", "tool": "list_files", "args": {"pattern": "**/*.md"}}),
            json.dumps({"type": "tool_call", "tool": "read_file", "args": {"path": "README.md"}}),
            json.dumps({"type": "final", "content": "README says this is Demo."}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway).run("summarize docs")

    assert result.completed
    assert result.final_answer == "README says this is Demo."
    assert [item["tool"] for item in result.tool_calls] == ["list_files", "read_file"]
    assert (tmp_path / ".agent_runs" / "memory.sqlite3").exists()

    summary = summarize_trace(Path(result.trace_path))
    assert summary["event_types"]["model_request"] == 3
    assert summary["event_types"]["tool_requested"] == 2
    assert summary["event_types"]["tool_completed"] == 2
    assert summary["event_types"]["final_answer"] == 1


def test_agent_loop_executes_multiple_tool_calls_from_one_response(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Readme\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            "\n".join(
                [
                    '{"type":"tool_call","tool":"read_file","args":{"path":"AGENTS.md"}}',
                    '{"type":"tool_call","tool":"read_file","args":{"path":"README.md"}}',
                ]
            ),
            json.dumps({"type": "final", "content": "read both files"}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway).run("read project docs")

    assert result.final_answer == "read both files"
    assert [item["args"]["path"] for item in result.tool_calls] == ["AGENTS.md", "README.md"]
    summary = summarize_trace(Path(result.trace_path))
    assert summary["event_types"]["tool_requested"] == 2
    assert summary["event_types"]["tool_completed"] == 2


def test_agent_loop_executes_dsml_tool_calls_with_absolute_paths(tmp_path: Path) -> None:
    agents = tmp_path / "AGENTS.md"
    readme = tmp_path / "README.md"
    agents.write_text("# Agents\n", encoding="utf-8")
    readme.write_text("# Readme\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            "\n".join(
                [
                    "<｜｜DSML｜｜tool_calls>",
                    json.dumps({"type": "read_file", "args": {"path": agents.as_posix()}}),
                    json.dumps({"type": "read_file", "args": {"path": readme.as_posix()}}),
                    "</｜｜DSML｜｜tool_calls>",
                ]
            ),
            json.dumps({"type": "final", "content": "read both files"}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway).run("read project docs")

    assert result.final_answer == "read both files"
    assert [item["args"]["path"] for item in result.tool_calls] == [agents.as_posix(), readme.as_posix()]
    assert "Agents" in result.tool_calls[0]["result"]
    assert "Readme" in result.tool_calls[1]["result"]


def test_agent_loop_reuses_memory_for_file_reads(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n\nHello runtime.\n", encoding="utf-8")
    first_gateway = ScriptedGateway(
        [
            json.dumps({"type": "tool_call", "tool": "read_file", "args": {"path": "README.md"}}),
            json.dumps({"type": "final", "content": "done"}),
        ]
    )
    AgentLoop(tmp_path, gateway=first_gateway).run("read README")

    second_gateway = ScriptedGateway(
        [
            json.dumps({"type": "tool_call", "tool": "read_file", "args": {"path": "README.md"}}),
            json.dumps({"type": "final", "content": "used memory"}),
        ]
    )
    result = AgentLoop(tmp_path, gateway=second_gateway).run("read README again")

    assert "[memory hit]" in result.tool_calls[0]["result"]
    summary = summarize_trace(Path(result.trace_path))
    assert summary["memory_hits"] == 1


def test_agent_loop_persists_session_context_between_runs(tmp_path: Path) -> None:
    first_gateway = ScriptedGateway([json.dumps({"type": "final", "content": "First answer mentions Docker."})])
    first = AgentLoop(tmp_path, gateway=first_gateway).run("explain deployment")

    second_gateway = ScriptedGateway([json.dumps({"type": "final", "content": "continued from session"})])
    second = AgentLoop(tmp_path, gateway=second_gateway).run("change the second point", session_id=first.session_id)

    assert second.session_id == first.session_id
    first_request = second_gateway.calls[0]
    assert any("Persistent session context follows" in message.content for message in first_request)
    assert any("First answer mentions Docker." in message.content for message in first_request)


def test_tui_agent_command_uses_agent_loop(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    output = StringIO()
    commands = iter(["/agent summarize docs", "/exit"])

    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = ScriptedGateway(
        [
            json.dumps({"type": "tool_call", "tool": "list_files", "args": {"pattern": "**/*.md"}}),
            json.dumps({"type": "final", "content": "Found README.md."}),
        ]
    )
    ui.run()

    text = output.getvalue()
    assert "model-driven coding loop" in text
    assert "Agent completed" in text
    assert "Found README.md." in text


def test_tui_agent_command_reuses_current_session(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    output = StringIO()
    commands = iter(["/agent first task", "/agent follow up", "/exit"])

    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = ScriptedGateway(
        [
            json.dumps({"type": "final", "content": "first answer"}),
            json.dumps({"type": "final", "content": "second answer"}),
        ]
    )
    ui.run()

    assert ui.agent_session_id is not None
    assert len(list((tmp_path / ".agent_runs" / "sessions").glob("session_*.json"))) == 1
    assert "session_id" in output.getvalue()


def test_agent_loop_applies_approved_edit(tmp_path: Path) -> None:
    target = tmp_path / "README.md"
    target.write_text("# Demo\nold line\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            json.dumps(
                {
                    "type": "tool_call",
                    "tool": "edit_file",
                    "args": {"path": "README.md", "old_text": "old line", "new_text": "new line"},
                }
            ),
            json.dumps({"type": "final", "content": "updated README"}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway, approval_callback=lambda path, diff: True).run("update README")

    assert result.completed
    assert target.read_text(encoding="utf-8") == "# Demo\nnew line\n"
    assert result.tool_calls[0]["tool"] == "edit_file"
    assert "Edit applied" in result.tool_calls[0]["result"]

    summary = summarize_trace(Path(result.trace_path))
    assert summary["event_types"]["edit_proposed"] == 1
    assert summary["event_types"]["edit_applied"] == 1


def test_agent_loop_rejects_unapproved_edit(tmp_path: Path) -> None:
    target = tmp_path / "README.md"
    target.write_text("# Demo\nold line\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            json.dumps(
                {
                    "type": "tool_call",
                    "tool": "edit_file",
                    "args": {"path": "README.md", "old_text": "old line", "new_text": "new line"},
                }
            ),
            json.dumps({"type": "final", "content": "edit was rejected"}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway, approval_callback=lambda path, diff: False).run("update README")

    assert target.read_text(encoding="utf-8") == "# Demo\nold line\n"
    assert "Edit rejected" in result.tool_calls[0]["result"]

    summary = summarize_trace(Path(result.trace_path))
    assert summary["event_types"]["edit_rejected"] == 1


def test_agent_loop_runs_allowlisted_command(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            json.dumps({"type": "tool_call", "tool": "run_command", "args": {"command": "python -m pytest -q"}}),
            json.dumps({"type": "final", "content": "tests pass"}),
        ]
    )

    result = AgentLoop(tmp_path, gateway=gateway).run("run tests")

    assert "exit_code: 0" in result.tool_calls[0]["result"]
    assert result.final_answer == "tests pass"


def test_agent_loop_blocks_unallowlisted_command(tmp_path: Path) -> None:
    try:
        run_allowlisted_command("python -c \"print('no')\"", tmp_path)
    except ValueError as exc:
        assert "not allowlisted" in str(exc)
    else:
        raise AssertionError("command should have been blocked")


def test_tui_agent_edit_confirmation(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "README.md"
    target.write_text("# Demo\nold line\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    output = StringIO()
    commands = iter(["/agent update README", "y", "/exit"])

    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = ScriptedGateway(
        [
            json.dumps(
                {
                    "type": "tool_call",
                    "tool": "edit_file",
                    "args": {"path": "README.md", "old_text": "old line", "new_text": "new line"},
                }
            ),
            json.dumps({"type": "final", "content": "done"}),
        ]
    )
    ui.run()

    assert target.read_text(encoding="utf-8") == "# Demo\nnew line\n"
    text = output.getvalue()
    assert "Proposed edit: README.md" in text
    assert "Agent completed" in text
