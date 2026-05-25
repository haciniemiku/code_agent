from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ToolStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    status: ToolStatus = ToolStatus.COMPLETED
    result: Any | None = None
    error: str | None = None
    id: str = field(default_factory=lambda: new_id("tool"))
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Artifact:
    path: str
    kind: str
    summary: str
    id: str = field(default_factory=lambda: new_id("artifact"))
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Step:
    index: int
    goal: str
    status: StepStatus = StepStatus.PENDING
    tool_calls: list[ToolCall] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: new_id("step"))
    created_at: str = field(default_factory=utc_now)
    completed_at: str | None = None

    def complete(self, note: str | None = None) -> None:
        self.status = StepStatus.COMPLETED
        self.completed_at = utc_now()
        if note:
            self.notes.append(note)

    def fail(self, error: str) -> None:
        self.status = StepStatus.FAILED
        self.completed_at = utc_now()
        self.notes.append(error)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentState:
    task: str
    workspace: str
    run_id: str = field(default_factory=lambda: new_id("run"))
    plan: list[str] = field(default_factory=list)
    plan_index: int = 0
    visited_files: dict[str, str] = field(default_factory=dict)
    decisions: list[str] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    pending_actions: list[dict[str, Any]] = field(default_factory=list)
    recent_messages: list[str] = field(default_factory=list)
    completed: bool = False
    error: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def mark_updated(self) -> None:
        self.updated_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["artifacts"] = [artifact.to_dict() for artifact in self.artifacts]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentState:
        artifacts = [Artifact(**item) for item in data.pop("artifacts", [])]
        state = cls(**data)
        state.artifacts = artifacts
        return state


@dataclass
class Checkpoint:
    run_id: str
    step_index: int
    state: dict[str, Any]
    workspace_fingerprint: dict[str, str]
    id: str = field(default_factory=lambda: new_id("checkpoint"))
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TraceEvent:
    run_id: str
    event_type: str
    payload: dict[str, Any]
    step_index: int | None = None
    id: str = field(default_factory=lambda: new_id("trace"))
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimePaths:
    root: Path
    checkpoints: Path
    traces: Path
    sessions: Path
    memory_db: Path
    artifacts: Path

    @classmethod
    def under(cls, workspace: Path) -> RuntimePaths:
        root = workspace / ".agent_runs"
        return cls(
            root=root,
            checkpoints=root / "checkpoints",
            traces=root / "traces",
            sessions=root / "sessions",
            memory_db=root / "memory.sqlite3",
            artifacts=workspace / "artifacts",
        )
