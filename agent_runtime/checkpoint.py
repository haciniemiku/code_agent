from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .models import AgentState, Checkpoint


class CheckpointStore:
    def __init__(self, checkpoint_dir: Path, workspace: Path):
        self.checkpoint_dir = checkpoint_dir
        self.workspace = workspace
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    def save(self, state: AgentState, step_index: int) -> Checkpoint:
        checkpoint = Checkpoint(
            run_id=state.run_id,
            step_index=step_index,
            state=state.to_dict(),
            workspace_fingerprint=self.fingerprint(),
        )
        path = self._checkpoint_path(state.run_id, step_index)
        path.write_text(json.dumps(checkpoint.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        self._latest_path(state.run_id).write_text(path.name, encoding="utf-8")
        return checkpoint

    def load_latest(self, run_id: str) -> tuple[AgentState, Checkpoint] | None:
        latest = self._latest_path(run_id)
        if not latest.exists():
            return None
        checkpoint_name = latest.read_text(encoding="utf-8").strip()
        path = self.checkpoint_dir / checkpoint_name
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        checkpoint = Checkpoint(**data)
        state = AgentState.from_dict(checkpoint.state)
        return state, checkpoint

    def fingerprint(self) -> dict[str, str]:
        result: dict[str, str] = {}
        ignored = {".git", ".agent_runs", "__pycache__", ".pytest_cache"}
        for path in self.workspace.rglob("*"):
            if not path.is_file():
                continue
            if any(part in ignored for part in path.parts):
                continue
            rel = path.relative_to(self.workspace).as_posix()
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
            result[rel] = digest
        return result

    def detect_drift(self, checkpoint: Checkpoint) -> list[str]:
        current = self.fingerprint()
        changed = []
        for path, digest in checkpoint.workspace_fingerprint.items():
            if current.get(path) != digest:
                changed.append(path)
        for path in current:
            if path not in checkpoint.workspace_fingerprint:
                changed.append(path)
        return sorted(changed)

    def _checkpoint_path(self, run_id: str, step_index: int) -> Path:
        return self.checkpoint_dir / f"{run_id}_step_{step_index:03d}.json"

    def _latest_path(self, run_id: str) -> Path:
        return self.checkpoint_dir / f"{run_id}_latest.txt"
