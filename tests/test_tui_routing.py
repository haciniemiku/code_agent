from __future__ import annotations

from io import StringIO

from agent_runtime.api_gateway import GatewayConfig
from agent_runtime.tui import TerminalUI


def test_tui_plain_repo_task_uses_agent_when_provider_is_real(monkeypatch) -> None:
    class FakeGateway:
        config = GatewayConfig(provider="deepseek", api_key="sk-test", model="deepseek-v4-pro")

    output = StringIO()
    commands = iter(["这个仓库是干什么的", "/exit"])
    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = FakeGateway()
    monkeypatch.setattr(ui, "run_agent_loop", lambda task: ui.write(f"agent loop: {task}"))

    ui.run()

    text = output.getvalue()
    assert "agent loop: 这个仓库是干什么的" in text
    assert "[running] task" not in text


def test_tui_plain_repo_task_in_mock_does_not_run_fast_scanner(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_RUNTIME_API_PROVIDER", raising=False)
    monkeypatch.delenv("AGENT_RUNTIME_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    output = StringIO()
    commands = iter(["分析这个仓库", "/exit"])

    TerminalUI(input_fn=lambda prompt: next(commands), output=output).run()

    text = output.getvalue()
    assert "fast deterministic scanner" in text
    assert "[running] task" not in text
