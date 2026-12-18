"""search_logs: find log lines and summarise what kinds of messages match."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Literal

from pydantic import Field

from backend.app.tools.base import BaseTool, TimeRangeInput, ToolOutput
from simulator.models import LogEntry, LogLevel

LEVEL_ORDER = {LogLevel.DEBUG: 0, LogLevel.INFO: 1, LogLevel.WARN: 2, LogLevel.ERROR: 3}

_HEX = re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def message_pattern(message: str) -> str:
    """Collapse ids and numbers so lines from the same template group together."""
    return _NUM.sub("<n>", _HEX.sub("<id>", message))


class SearchLogsInput(TimeRangeInput):
    service: str | None = Field(None, description="Only logs from this service.")
    query: str | None = Field(
        None, description="Case-insensitive. Every whitespace-separated term must appear in the message.")
    min_level: LogLevel | None = Field(None, description="Minimum level, e.g. WARN returns WARN and ERROR.")
    trace_id: str | None = Field(None, description="Only logs attached to this trace.")
    limit: int = Field(50, ge=1, le=500, description="Maximum log lines returned. Summaries cover all matches.")
    order: Literal["asc", "desc"] = Field("asc", description="asc = oldest first, desc = newest first.")


class LogPattern(ToolOutput):
    pattern: str
    count: int
    first_seen: datetime
    last_seen: datetime
    services: list[str]
    levels: list[LogLevel]
    example_id: str


class SearchLogsOutput(ToolOutput):
    total_matches: int
    returned: int
    truncated: bool
    first_seen: datetime | None
    last_seen: datetime | None
    counts_by_service: dict[str, int]
    counts_by_level: dict[str, int]
    patterns: list[LogPattern] = Field(description="Most frequent message templates among all matches (top 10).")
    logs: list[LogEntry]


class SearchLogsTool(BaseTool[SearchLogsInput, SearchLogsOutput]):
    name = "search_logs"
    description = (
        "Search structured service logs in the incident's telemetry window. Filter by service, minimum level, "
        "text terms, trace id and time range. Returns matching lines plus counts by service and level and the "
        "most frequent message patterns, so you can see what dominates without reading every line."
    )
    input_model = SearchLogsInput
    output_model = SearchLogsOutput

    def run(self, params: SearchLogsInput) -> SearchLogsOutput:
        service = self.ctx.require_service(params.service) if params.service else None
        start, end = self.ctx.telemetry.clamp(params.start, params.end)
        terms = params.query.lower().split() if params.query else []
        floor = LEVEL_ORDER[params.min_level] if params.min_level else 0

        matches: list[LogEntry] = []
        for entry in self.ctx.telemetry.logs:
            if not (start <= entry.timestamp <= end):
                continue
            if service and entry.service != service:
                continue
            if LEVEL_ORDER[entry.level] < floor:
                continue
            if params.trace_id and entry.trace_id != params.trace_id:
                continue
            if terms:
                text = entry.message.lower()
                if not all(t in text for t in terms):
                    continue
            matches.append(entry)

        groups: dict[str, list[LogEntry]] = {}
        for entry in matches:
            groups.setdefault(message_pattern(entry.message), []).append(entry)
        patterns = [
            LogPattern(pattern=p, count=len(es), first_seen=es[0].timestamp, last_seen=es[-1].timestamp,
                       services=sorted({e.service for e in es}), levels=sorted({e.level for e in es},
                                                                               key=LEVEL_ORDER.get),
                       example_id=es[0].id)
            for p, es in groups.items()
        ]
        patterns.sort(key=lambda p: (-p.count, p.first_seen, p.pattern))

        ordered = matches if params.order == "asc" else list(reversed(matches))
        page = ordered[: params.limit]
        return SearchLogsOutput(
            total_matches=len(matches),
            returned=len(page),
            truncated=len(matches) > len(page),
            first_seen=matches[0].timestamp if matches else None,
            last_seen=matches[-1].timestamp if matches else None,
            counts_by_service=dict(sorted(Counter(e.service for e in matches).items())),
            counts_by_level={lvl.value: n for lvl, n in sorted(Counter(e.level for e in matches).items(),
                                                                key=lambda kv: LEVEL_ORDER[kv[0]])},
            patterns=patterns[:10],
            logs=page,
        )
