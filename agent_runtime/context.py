from __future__ import annotations

from dataclasses import dataclass

from .memory import MemoryStore
from .models import AgentState


@dataclass(frozen=True)
class ContextBuildResult:
    prompt: str
    raw_length: int
    governed_length: int
    memory_hits: list[str]
    sections: dict[str, str]


class ContextBuilder:
    """Builds a layered, budget-aware prompt from runtime state and memory."""

    def __init__(self, memory: MemoryStore, budget_chars: int = 6000):
        self.memory = memory
        self.budget_chars = budget_chars

    def build(self, state: AgentState) -> ContextBuildResult:
        memory_records = self.memory.search(limit=40)
        memory_hits = [record.key for record in memory_records]

        raw_sections = {
            "task": state.task,
            "recent_messages": "\n".join(state.recent_messages[-12:]),
            "plan": self._format_plan(state),
            "visited_files": self._format_visited_files(state, full=True),
            "decisions": "\n".join(f"- {item}" for item in state.decisions),
            "long_term_memory": "\n".join(
                f"- {record.kind}:{record.key}: {record.value}" for record in memory_records
            ),
        }
        raw_prompt = self._join(raw_sections)

        governed_sections = {
            "task": state.task,
            "active_plan": self._format_plan(state),
            "file_summaries": self._format_visited_files(state, full=False),
            "key_decisions": "\n".join(f"- {item}" for item in state.decisions[-8:]),
            "long_term_memory": self._format_memory(memory_records),
            "recent_messages": "\n".join(state.recent_messages[-4:]),
        }
        prompt = self._fit_budget(governed_sections)
        return ContextBuildResult(
            prompt=prompt,
            raw_length=len(raw_prompt),
            governed_length=len(prompt),
            memory_hits=memory_hits,
            sections=governed_sections,
        )

    def _fit_budget(self, sections: dict[str, str]) -> str:
        prompt = self._join(sections)
        if len(prompt) <= self.budget_chars:
            return prompt

        trimmed = sections.copy()
        for name in ("recent_messages", "long_term_memory", "file_summaries"):
            current = self._join(trimmed)
            excess = len(current) - self.budget_chars
            if excess <= 0:
                break
            value = trimmed.get(name, "")
            if len(value) <= 240:
                continue
            keep = max(240, len(value) - excess - 20)
            if keep < len(value):
                trimmed[name] = value[:keep] + "\n[trimmed]"
        return self._join(trimmed)[: self.budget_chars]

    @staticmethod
    def _join(sections: dict[str, str]) -> str:
        parts = []
        for name, content in sections.items():
            if content:
                parts.append(f"## {name}\n{content}")
        return "\n\n".join(parts)

    @staticmethod
    def _format_plan(state: AgentState) -> str:
        rows = []
        for index, item in enumerate(state.plan):
            marker = "done" if index < state.plan_index else "next" if index == state.plan_index else "todo"
            rows.append(f"- [{marker}] {item}")
        return "\n".join(rows)

    @staticmethod
    def _format_visited_files(state: AgentState, full: bool) -> str:
        rows = []
        for path, summary in sorted(state.visited_files.items()):
            if full:
                rows.append(f"### {path}\n{summary}")
            else:
                rows.append(f"- {path}: {summary[:240]}")
        return "\n".join(rows)

    @staticmethod
    def _format_memory(records) -> str:
        rows = []
        for record in records[:12]:
            if record.kind == "file_summary":
                rows.append(f"- file {record.key}: {record.value.get('summary', '')[:220]}")
            elif record.kind == "decision":
                rows.append(f"- decision {record.key}: {record.value.get('text', '')}")
            else:
                rows.append(f"- {record.kind} {record.key}: {str(record.value)[:180]}")
        return "\n".join(rows)
