"""Runs the investigation tools for the LLM, inside a budget, and remembers what it saw.

Every record id that appears in any tool output is remembered, so the engine can
later check that the evidence the model cites really came from the data.
"""

from __future__ import annotations

import json
from typing import Any

from backend.app.agents.schemas import ToolCallRecord
from backend.app.tools import BaseTool

MAX_RESULT_CHARS = 24_000
ID_KEYS = {"id", "trace_id", "span_id", "example_id"}
BUDGET_MESSAGE = "Tool budget for this step is used up. Do not call more tools; give your final answer now."


def _collect_ids(value: Any, out: set[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ID_KEYS and isinstance(v, str):
                out.add(v)
            else:
                _collect_ids(v, out)
    elif isinstance(value, list):
        for v in value:
            _collect_ids(v, out)


def _summarise(data: dict[str, Any]) -> str:
    keys = ("total_matches", "returned", "error_count", "service")
    parts = [f"{k}={data[k]}" for k in keys if k in data]
    if "series" in data:
        parts.append(f"series={len(data['series'])}")
    if "edges" in data:
        parts.append(f"edges={len(data['edges'])}")
    return ", ".join(parts)


class ToolExecutor:
    """Shared across the whole investigation: one global budget, one call log."""

    def __init__(self, tools: dict[str, BaseTool], max_calls: int):
        self.tools = tools
        self.max_calls = max_calls
        self.calls: list[ToolCallRecord] = []
        self.seen_ids: set[str] = set()

    @property
    def used(self) -> int:
        return len(self.calls)

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in self.tools.values()]

    def scoped(self, node: str, limit: int) -> ScopedExecutor:
        return ScopedExecutor(self, node, limit)

    def _run(self, node: str, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        tool = self.tools.get(name)
        if tool is None:
            record = ToolCallRecord(node=node, tool=name, arguments=arguments, ok=False,
                                    error=f"unknown tool {name!r}")
            self.calls.append(record)
            return f"Error: unknown tool {name!r}. Available: {', '.join(self.tools)}", True
        result = tool.invoke(arguments)
        if not result.ok:
            self.calls.append(ToolCallRecord(node=node, tool=name, arguments=arguments, ok=False, error=result.error))
            return f"Error: {result.error}", True
        _collect_ids(result.data, self.seen_ids)
        self.calls.append(ToolCallRecord(node=node, tool=name, arguments=arguments, ok=True,
                                         summary=_summarise(result.data or {})))
        text = json.dumps(result.data, separators=(",", ":"), default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = (text[:MAX_RESULT_CHARS] + f"... [truncated {len(text) - MAX_RESULT_CHARS} chars; "
                    "narrow the query (service, time range, lower limit) to see the rest]")
        return text, False


class ScopedExecutor:
    """One step's view of the executor: a step limit on top of the global budget."""

    def __init__(self, parent: ToolExecutor, node: str, limit: int):
        self.parent = parent
        self.node = node
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return min(self.limit - self.used, self.parent.remaining)

    def specs(self) -> list[dict[str, Any]]:
        return self.parent.specs()

    def execute(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """Returns (content for the model, is_error)."""
        if self.remaining <= 0:
            return BUDGET_MESSAGE, True
        self.used += 1
        return self.parent._run(self.node, name, arguments)
