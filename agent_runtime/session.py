from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .models import new_id, utc_now


@dataclass
class SessionMessage:
    role: str
    content: str
    run_id: str | None = None
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentSession:
    session_id: str = field(default_factory=lambda: new_id("session"))
    title: str = ""
    messages: list[SessionMessage] = field(default_factory=list)
    run_ids: list[str] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def touch(self) -> None:
        self.updated_at = utc_now()

    def add_message(self, role: str, content: str, run_id: str | None = None) -> None:
        self.messages.append(SessionMessage(role=role, content=content, run_id=run_id))
        if not self.title and role == "user":
            self.title = content[:80]
        self.touch()

    def add_run(self, run_id: str) -> None:
        if run_id not in self.run_ids:
            self.run_ids.append(run_id)
        self.touch()

    def add_touched_files(self, paths: list[str]) -> None:
        seen = set(self.touched_files)
        for path in paths:
            if path and path not in seen:
                self.touched_files.append(path)
                seen.add(path)
        self.touch()

    def recent_messages(self, limit: int = 8) -> list[str]:
        rows = []
        for message in self.messages[-limit:]:
            text = message.content.strip().replace("\n", " ")
            if len(text) > 500:
                text = text[:500] + "..."
            rows.append(f"{message.role}: {text}")
        return rows

    def summary(self) -> str:
        lines = [
            f"session_id: {self.session_id}",
            f"title: {self.title or '(untitled)'}",
        ]
        if self.run_ids:
            lines.append("run_ids: " + ", ".join(self.run_ids[-5:]))
        if self.touched_files:
            lines.append("touched_files: " + ", ".join(self.touched_files[-20:]))
        recent = self.recent_messages(limit=6)
        if recent:
            lines.append("recent_messages:")
            lines.extend(f"- {item}" for item in recent)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["messages"] = [message.to_dict() for message in self.messages]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentSession:
        messages = [SessionMessage(**item) for item in data.pop("messages", [])]
        session = cls(**data)
        session.messages = messages
        return session


class SessionStore:
    def __init__(self, session_dir: Path):
        self.session_dir = session_dir
        self.session_dir.mkdir(parents=True, exist_ok=True)

    def create(self, title: str = "") -> AgentSession:
        session = AgentSession(title=title[:80])
        self.save(session)
        return session

    def load(self, session_id: str) -> AgentSession:
        path = self._session_path(session_id)
        if not path.exists():
            raise ValueError(f"session not found: {session_id}")
        return AgentSession.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save(self, session: AgentSession) -> None:
        session.touch()
        self._session_path(session.session_id).write_text(
            json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_recent(self, limit: int = 10) -> list[AgentSession]:
        paths = sorted(
            self.session_dir.glob("session_*.json"),
            key=lambda path: (path.stat().st_mtime, path.name),
            reverse=True,
        )
        sessions = []
        for path in paths[:limit]:
            sessions.append(AgentSession.from_dict(json.loads(path.read_text(encoding="utf-8"))))
        return sessions

    def _session_path(self, session_id: str) -> Path:
        if "/" in session_id or "\\" in session_id:
            raise ValueError("session_id must not contain path separators")
        return self.session_dir / f"{session_id}.json"
