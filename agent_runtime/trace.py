from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import TraceEvent


class TraceRecorder:
    def __init__(self, trace_dir: Path):
        self.trace_dir = trace_dir
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any],
        step_index: int | None = None,
    ) -> TraceEvent:
        event = TraceEvent(
            run_id=run_id,
            event_type=event_type,
            payload=payload,
            step_index=step_index,
        )
        path = self.trace_dir / f"{run_id}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
        return event
