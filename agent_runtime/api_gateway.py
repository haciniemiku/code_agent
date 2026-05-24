from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable


DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_RETRIES = 2
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-v4-pro"


@dataclass(frozen=True)
class GatewayConfig:
    provider: str = "mock"
    api_key: str = ""
    base_url: str = ""
    model: str = "mock-local"
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_RETRIES
    temperature: float = 0.2

    @classmethod
    def from_env(cls) -> GatewayConfig:
        provider = normalize_provider(os.environ.get("AGENT_RUNTIME_API_PROVIDER", ""))
        if provider == "auto":
            if os.environ.get("DEEPSEEK_API_KEY", "").strip():
                provider = "deepseek"
            elif os.environ.get("AGENT_RUNTIME_API_KEY", "").strip():
                provider = "openai-compatible"
            else:
                provider = "mock"
        return cls.for_provider(provider)

    @classmethod
    def for_provider(cls, provider: str) -> GatewayConfig:
        provider = normalize_provider(provider)
        api_key = os.environ.get("AGENT_RUNTIME_API_KEY", "").strip()
        base_url = os.environ.get("AGENT_RUNTIME_API_BASE_URL", "").strip()
        model = os.environ.get("AGENT_RUNTIME_API_MODEL", "").strip()
        timeout = float(os.environ.get("AGENT_RUNTIME_API_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
        retries = int(os.environ.get("AGENT_RUNTIME_API_RETRIES", DEFAULT_RETRIES))
        temperature = float(os.environ.get("AGENT_RUNTIME_API_TEMPERATURE", "0.2"))

        if provider == "deepseek":
            api_key = api_key or os.environ.get("DEEPSEEK_API_KEY", "").strip()
            base_url = base_url or os.environ.get("DEEPSEEK_API_BASE_URL", "").strip() or DEEPSEEK_BASE_URL
            model = model or os.environ.get("DEEPSEEK_API_MODEL", "").strip() or DEEPSEEK_DEFAULT_MODEL

        if provider == "mock":
            return cls(
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model=model or "mock-local",
                timeout_seconds=timeout,
                max_retries=retries,
                temperature=temperature,
            )

        return cls(
            provider=provider,
            api_key=api_key,
            base_url=base_url or "https://api.openai.com/v1",
            model=model,
            timeout_seconds=timeout,
            max_retries=retries,
            temperature=temperature,
        )

    def validate(self) -> None:
        if self.provider == "mock":
            return
        if self.provider not in {"openai-compatible", "openai_compatible", "openai", "deepseek"}:
            raise ValueError(f"unsupported API provider: {self.provider}")
        if not self.api_key:
            raise ValueError("AGENT_RUNTIME_API_KEY is required for real API providers")
        if not self.model:
            raise ValueError("AGENT_RUNTIME_API_MODEL is required for real API providers")

    def redacted_summary(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.base_url or "(not set)",
            "model": self.model,
            "api_key": redact_secret(self.api_key),
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
            "temperature": self.temperature,
        }


@dataclass(frozen=True)
class GatewayMessage:
    role: str
    content: str


@dataclass(frozen=True)
class GatewayResponse:
    provider: str
    model: str
    content: str
    raw: dict[str, Any]


class ApiGateway:
    def __init__(
        self,
        config: GatewayConfig | None = None,
        opener: Callable[..., Any] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        self.config = config or GatewayConfig.from_env()
        self.opener = opener or urllib.request.urlopen
        self.sleeper = sleeper

    def ask(self, prompt: str, system: str = "You are a concise coding assistant.") -> GatewayResponse:
        messages = [
            GatewayMessage(role="system", content=system),
            GatewayMessage(role="user", content=prompt),
        ]
        return self.complete(messages)

    def complete(self, messages: list[GatewayMessage]) -> GatewayResponse:
        self.config.validate()
        if self.config.provider == "mock":
            return self._mock_response(messages)
        return self._chat_completion(messages)

    def _mock_response(self, messages: list[GatewayMessage]) -> GatewayResponse:
        user_text = next((item.content for item in reversed(messages) if item.role == "user"), "")
        content = (
            "API gateway is in mock mode. "
            "Set AGENT_RUNTIME_API_PROVIDER, AGENT_RUNTIME_API_KEY, "
            "AGENT_RUNTIME_API_BASE_URL, and AGENT_RUNTIME_API_MODEL to call a real model. "
            f"Received: {user_text}"
        )
        return GatewayResponse(
            provider="mock",
            model=self.config.model,
            content=content,
            raw={"mock": True, "message_count": len(messages)},
        )

    def _chat_completion(self, messages: list[GatewayMessage]) -> GatewayResponse:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.config.model,
            "messages": [{"role": item.role, "content": item.content} for item in messages],
            "temperature": self.config.temperature,
        }
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            request = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with self.opener(request, timeout=self.config.timeout_seconds) as response:
                    data = json.loads(response.read().decode("utf-8"))
                return GatewayResponse(
                    provider=self.config.provider,
                    model=str(data.get("model") or self.config.model),
                    content=extract_chat_content(data),
                    raw=data,
                )
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code not in {429, 500, 502, 503, 504} or attempt >= self.config.max_retries:
                    raise RuntimeError(f"API request failed with HTTP {exc.code}: {read_error_body(exc)}") from exc
            except urllib.error.URLError as exc:
                last_error = exc
                if attempt >= self.config.max_retries:
                    raise RuntimeError(f"API request failed: {exc.reason}") from exc
            except (TimeoutError, socket.timeout) as exc:
                last_error = exc
                if attempt >= self.config.max_retries:
                    raise RuntimeError(f"API request timed out after {self.config.timeout_seconds}s") from exc

            self.sleeper(min(2**attempt, 4))

        raise RuntimeError(f"API request failed: {last_error}")


def extract_chat_content(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def read_error_body(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", errors="replace").strip()
    except Exception:  # noqa: BLE001 - best-effort diagnostic only.
        body = ""
    return body[:500]


def redact_secret(value: str) -> str:
    if not value:
        return "(not set)"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def normalize_provider(provider: str) -> str:
    normalized = provider.strip().lower()
    aliases = {
        "": "auto",
        "auto": "auto",
        "openai_compatible": "openai-compatible",
        "openai": "openai-compatible",
        "deepseek": "deepseek",
        "mock": "mock",
    }
    return aliases.get(normalized, normalized)
