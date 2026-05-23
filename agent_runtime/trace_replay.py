from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def load_events(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(path)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def summarize_trace(path: Path) -> dict[str, Any]:
    events = load_events(path)
    event_counts = Counter(event["event_type"] for event in events)
    tool_counts: Counter[str] = Counter()
    context_lengths = []
    memory_hits = 0
    resume_events = []

    for event in events:
        payload = event.get("payload", {})
        if event.get("event_type") == "context_build":
            context_lengths.append(
                {
                    "step_index": event.get("step_index"),
                    "raw_length": payload.get("raw_length"),
                    "governed_length": payload.get("governed_length"),
                }
            )
        if event.get("event_type") == "memory_hit":
            memory_hits += 1
        if event.get("event_type") == "resume":
            resume_events.append(payload)
        for call in payload.get("tool_calls", []):
            tool_counts[f"{call.get('name')}:{call.get('status')}"] += 1

    return {
        "trace": str(path),
        "event_count": len(events),
        "event_types": dict(event_counts),
        "tool_calls": dict(tool_counts),
        "memory_hits": memory_hits,
        "context_lengths": context_lengths,
        "resume_events": resume_events,
    }


def render_summary(summary: dict[str, Any]) -> str:
    lines = [
        f"Trace: {summary['trace']}",
        f"Events: {summary['event_count']}",
        "Event types:",
    ]
    for name, count in sorted(summary["event_types"].items()):
        lines.append(f"- {name}: {count}")
    lines.append("Tool calls:")
    for name, count in sorted(summary["tool_calls"].items()):
        lines.append(f"- {name}: {count}")
    lines.append(f"Memory hits: {summary['memory_hits']}")
    if summary["context_lengths"]:
        lines.append("Context builds:")
        for item in summary["context_lengths"]:
            lines.append(
                f"- step {item['step_index']}: raw={item['raw_length']} governed={item['governed_length']}"
            )
    if summary["resume_events"]:
        lines.append("Resume events:")
        for item in summary["resume_events"]:
            lines.append(f"- from_step={item.get('from_step')} drift={item.get('workspace_drift', [])}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay and summarize an Agent Runtime JSONL trace.")
    parser.add_argument("trace", type=Path, help="path to a trace JSONL file")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args()

    summary = summarize_trace(args.trace)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(render_summary(summary))


if __name__ == "__main__":
    main()
