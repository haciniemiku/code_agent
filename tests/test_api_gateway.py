from __future__ import annotations

import json
import socket
from io import StringIO

from agent_runtime.api_gateway import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_DEFAULT_MODEL,
    ApiGateway,
    GatewayConfig,
    GatewayMessage,
    GatewayResponse,
    normalize_provider,
    redact_secret,
)
from agent_runtime.tui import TerminalUI


def test_api_gateway_mock_mode_answers_without_network() -> None:
    gateway = ApiGateway(GatewayConfig(provider="mock", model="mock-test"))

    response = gateway.ask("hello")

    assert response.provider == "mock"
    assert response.model == "mock-test"
    assert "mock mode" in response.content
    assert "hello" in response.content


def test_api_gateway_redacts_secret() -> None:
    assert redact_secret("") == "(not set)"
    assert redact_secret("short") == "***"
    assert redact_secret("sk-abcdefghijkl") == "sk-a...ijkl"


def test_api_gateway_loads_deepseek_env(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_RUNTIME_API_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")

    config = GatewayConfig.from_env()

    assert config.provider == "deepseek"
    assert config.api_key == "sk-deepseek"
    assert config.base_url == DEEPSEEK_BASE_URL
    assert config.model == DEEPSEEK_DEFAULT_MODEL


def test_api_gateway_auto_detects_deepseek_key(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_RUNTIME_API_PROVIDER", raising=False)
    monkeypatch.delenv("AGENT_RUNTIME_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")

    config = GatewayConfig.from_env()

    assert config.provider == "deepseek"
    assert config.api_key == "sk-deepseek"
    assert config.base_url == DEEPSEEK_BASE_URL
    assert config.model == DEEPSEEK_DEFAULT_MODEL


def test_api_gateway_auto_provider_env_detects_deepseek(monkeypatch) -> None:
    monkeypatch.setenv("AGENT_RUNTIME_API_PROVIDER", "auto")
    monkeypatch.delenv("AGENT_RUNTIME_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")

    config = GatewayConfig.from_env()

    assert config.provider == "deepseek"
    assert config.api_key == "sk-deepseek"


def test_api_gateway_normalizes_provider_aliases() -> None:
    assert normalize_provider("") == "auto"
    assert normalize_provider("openai") == "openai-compatible"
    assert normalize_provider("openai_compatible") == "openai-compatible"


def test_api_gateway_openai_compatible_payload() -> None:
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return json.dumps(
                {
                    "model": "test-model",
                    "choices": [{"message": {"content": "gateway ok"}}],
                }
            ).encode("utf-8")

    def fake_opener(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse()

    gateway = ApiGateway(
        GatewayConfig(
            provider="openai-compatible",
            api_key="sk-test",
            base_url="https://example.test/v1",
            model="test-model",
            timeout_seconds=3,
        ),
        opener=fake_opener,
        sleeper=lambda seconds: None,
    )

    response = gateway.complete([GatewayMessage(role="user", content="ping")])

    assert response.content == "gateway ok"
    assert captured["url"] == "https://example.test/v1/chat/completions"
    assert captured["timeout"] == 3
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["payload"]["model"] == "test-model"
    assert captured["payload"]["messages"] == [{"role": "user", "content": "ping"}]


def test_api_gateway_wraps_timeout_error() -> None:
    def timeout_opener(request, timeout):
        raise socket.timeout("read operation timed out")

    gateway = ApiGateway(
        GatewayConfig(
            provider="openai-compatible",
            api_key="sk-test",
            base_url="https://example.test/v1",
            model="test-model",
            timeout_seconds=1,
            max_retries=0,
        ),
        opener=timeout_opener,
        sleeper=lambda seconds: None,
    )

    try:
        gateway.complete([GatewayMessage(role="user", content="ping")])
    except RuntimeError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("timeout should be wrapped")


def test_tui_ask_uses_api_gateway_mock(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_RUNTIME_API_PROVIDER", raising=False)
    monkeypatch.delenv("AGENT_RUNTIME_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    output = StringIO()
    commands = iter(["/api", "/ask hello gateway", "/exit"])

    TerminalUI(input_fn=lambda prompt: next(commands), output=output).run()

    text = output.getvalue()
    assert "API gateway" in text
    assert "provider" in text
    assert "API response via mock" in text
    assert "hello gateway" in text


def test_tui_can_switch_api_provider_with_command(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")
    output = StringIO()
    commands = iter(["/api use mock", "/api", "/exit"])

    TerminalUI(input_fn=lambda prompt: next(commands), output=output).run()

    text = output.getvalue()
    assert "API provider selected" in text
    assert "provider                     mock" in text


def test_tui_can_select_api_provider_interactively(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")
    output = StringIO()
    commands = iter(["/api select", "2", "/exit"])

    TerminalUI(input_fn=lambda prompt: next(commands), output=output).run()

    text = output.getvalue()
    assert "Choose API provider" in text
    assert "API provider selected" in text
    assert "provider                     deepseek" in text


def test_tui_plain_chat_uses_configured_api_gateway() -> None:
    class FakeGateway:
        config = GatewayConfig(provider="deepseek", api_key="sk-test", model="deepseek-v4-pro")

        def ask(self, prompt):
            return GatewayResponse(provider="deepseek", model="deepseek-v4-pro", content=f"agent answered: {prompt}", raw={})

    output = StringIO()
    commands = iter(["你是谁", "/exit"])
    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = FakeGateway()

    ui.run()

    text = output.getvalue()
    assert "agent answered: 你是谁" in text
    assert "把普通聊天当成仓库任务跑" not in text


def test_tui_unclassified_chat_uses_configured_api_gateway() -> None:
    class FakeGateway:
        config = GatewayConfig(provider="deepseek", api_key="sk-test", model="deepseek-v4-pro")

        def ask(self, prompt):
            return GatewayResponse(provider="deepseek", model="deepseek-v4-pro", content=f"agent answered: {prompt}", raw={})

    output = StringIO()
    commands = iter(["随便聊两句", "/exit"])
    ui = TerminalUI(input_fn=lambda prompt: next(commands), output=output)
    ui.api_gateway = FakeGateway()

    ui.run()

    text = output.getvalue()
    assert "agent answered: 随便聊两句" in text
    assert "looked like chat" not in text
