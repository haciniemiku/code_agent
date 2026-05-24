from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ToolBoundaryError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolResult:
    value: Any
    summary: str


class ToolAdapter:
    """Controlled file-system tools used by the runtime."""

    def __init__(self, workspace: Path, artifact_dir: Path):
        self.workspace = workspace.resolve()
        self.artifact_dir = artifact_dir.resolve()
        self.artifact_dir.mkdir(parents=True, exist_ok=True)

    def list_files(self, pattern: str = "**/*") -> ToolResult:
        files = []
        for path in self.workspace.glob(pattern):
            if path.is_file() and self._is_allowed_read(path):
                files.append(path.relative_to(self.workspace).as_posix())
        files.sort()
        return ToolResult(value=files, summary=f"listed {len(files)} files")

    def read_file(self, path: str) -> ToolResult:
        target = self._resolve_workspace_path(path)
        if not self._is_allowed_read(target):
            raise ToolBoundaryError(f"read denied: {path}")
        text = target.read_text(encoding="utf-8", errors="replace")
        return ToolResult(value=text, summary=f"read {path} ({len(text)} chars)")

    def write_file(self, path: str, content: str) -> ToolResult:
        target = self._resolve_writable_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return ToolResult(value=target.relative_to(self.workspace).as_posix(), summary=f"wrote {path}")

    def replace_text(self, path: str, old_text: str, new_text: str) -> ToolResult:
        target = self._resolve_workspace_path(path)
        if not self._is_allowed_read(target):
            raise ToolBoundaryError(f"write denied: {path}")
        content = target.read_text(encoding="utf-8", errors="replace")
        if old_text not in content:
            raise ToolBoundaryError(f"old_text not found in {path}")
        updated = content.replace(old_text, new_text, 1)
        target.write_text(updated, encoding="utf-8")
        return ToolResult(value=target.relative_to(self.workspace).as_posix(), summary=f"replaced text in {path}")

    def write_artifact(self, name: str, content: str) -> ToolResult:
        if "/" in name or "\\" in name:
            raise ToolBoundaryError("artifact name must not contain path separators")
        target = self.artifact_dir / name
        target.write_text(content, encoding="utf-8")
        return ToolResult(
            value=target.as_posix(),
            summary=f"wrote artifact {target.relative_to(self.workspace).as_posix()}",
        )

    def _resolve_workspace_path(self, path: str) -> Path:
        target = (self.workspace / path).resolve()
        if not target.is_relative_to(self.workspace):
            raise ToolBoundaryError(f"path escapes workspace: {path}")
        if not target.exists() or not target.is_file():
            raise ToolBoundaryError(f"file not found: {path}")
        return target

    def _resolve_writable_path(self, path: str) -> Path:
        target = (self.workspace / path).resolve()
        if not target.is_relative_to(self.workspace):
            raise ToolBoundaryError(f"path escapes workspace: {path}")
        if self._is_noise(target):
            raise ToolBoundaryError(f"write denied: {path}")
        return target

    @staticmethod
    def _is_noise(path: Path) -> bool:
        ignored = {".git", ".agent_runs", "__pycache__", ".pytest_cache", "artifacts"}
        return any(part in ignored for part in path.parts)

    def _is_allowed_read(self, path: Path) -> bool:
        return path.resolve().is_relative_to(self.workspace) and not self._is_noise(path)
