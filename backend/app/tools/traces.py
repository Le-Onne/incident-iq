"""get_traces: sampled distributed traces, with where time went and where errors started."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from backend.app.tools._stats import mean, percentile
from backend.app.tools.base import BaseTool, TimeRangeInput, ToolError, ToolOutput
from simulator.models import Span, SpanStatus, Trace


class GetTracesInput(TimeRangeInput):
    trace_id: str | None = Field(None, description="Fetch one trace by id (other filters still apply).")
    service: str | None = Field(None, description="Only traces with at least one span from this service.")
    operation: str | None = Field(
        None, description="Case-insensitive substring of a span operation, e.g. 'acquire_connection' or 'checkout'.")
    status: SpanStatus | None = Field(None, description="OK or ERROR (the trace's overall status).")
    min_duration_ms: float | None = Field(None, ge=0, description="Only traces at least this slow end to end.")
    sort: Literal["start", "duration"] = Field("start", description="start = oldest first, duration = slowest first.")
    limit: int = Field(10, ge=1, le=100, description="Maximum traces returned. Aggregates cover all matches.")
    include_spans: bool = Field(True, description="Include every span of each returned trace.")


class SpanRef(ToolOutput):
    span_id: str
    service: str
    operation: str
    self_ms: float = Field(description="Time spent in this span excluding its children.")


class ErrorOrigin(ToolOutput):
    span_id: str
    service: str
    operation: str
    error_type: str | None
    http_status: int | None


class TraceSummary(ToolOutput):
    trace_id: str
    root_operation: str
    start: datetime
    duration_ms: float
    status: SpanStatus
    span_count: int
    services: list[str]
    slowest_span: SpanRef = Field(description="Span with the largest self time.")
    error_origin: ErrorOrigin | None = Field(description="Deepest failing span: where the error started.")
    spans: list[Span] | None = None


class SpanStat(ToolOutput):
    service: str
    operation: str
    count: int
    error_count: int
    mean_ms: float = Field(description="Mean span duration including children.")
    mean_self_ms: float = Field(description="Mean time spent in the span itself, excluding children.")
    p50_ms: float
    p99_ms: float
    max_ms: float


class GetTracesOutput(ToolOutput):
    total_matches: int
    returned: int
    truncated: bool
    error_count: int
    duration_p50_ms: float | None
    duration_p99_ms: float | None
    error_origins: dict[str, int] = Field(
        description="Count of failing traces by 'service operation' of their error origin.")
    span_breakdown: list[SpanStat] = Field(description="Per service/operation span durations across all matches, "
                                                       "largest mean self time first (where time is actually spent).")
    traces: list[TraceSummary]


def _self_times(trace: Trace) -> dict[str, float]:
    child_total: dict[str, float] = {}
    for s in trace.spans:
        if s.parent_span_id:
            child_total[s.parent_span_id] = child_total.get(s.parent_span_id, 0.0) + s.duration_ms
    return {s.span_id: max(0.0, round(s.duration_ms - child_total.get(s.span_id, 0.0), 2)) for s in trace.spans}


def _error_origin(trace: Trace) -> ErrorOrigin | None:
    failed = [s for s in trace.spans if s.status == SpanStatus.ERROR]
    parents_of_failed = {s.parent_span_id for s in failed}
    leaves = [s for s in failed if s.span_id not in parents_of_failed]
    if not leaves:
        return None
    s = leaves[-1]
    return ErrorOrigin(span_id=s.span_id, service=s.service, operation=s.operation,
                       error_type=s.attributes.get("error.type"), http_status=s.attributes.get("http.status_code"))


def _summarise(trace: Trace, include_spans: bool) -> TraceSummary:
    self_ms = _self_times(trace)
    slowest = max(trace.spans, key=lambda s: (self_ms[s.span_id], s.span_id))
    return TraceSummary(
        trace_id=trace.trace_id, root_operation=trace.root_operation, start=trace.start,
        duration_ms=trace.duration_ms, status=trace.status, span_count=len(trace.spans),
        services=sorted({s.service for s in trace.spans}),
        slowest_span=SpanRef(span_id=slowest.span_id, service=slowest.service, operation=slowest.operation,
                             self_ms=self_ms[slowest.span_id]),
        error_origin=_error_origin(trace),
        spans=list(trace.spans) if include_spans else None,
    )


class GetTracesTool(BaseTool[GetTracesInput, GetTracesOutput]):
    name = "get_traces"
    description = (
        "Search sampled distributed traces (checkout and product-browse requests). Filter by trace id, service, "
        "operation, status, minimum duration and time range. Returns per-trace summaries (slowest span, where an "
        "error originated) and, across all matches, a per-operation latency breakdown and error-origin counts."
    )
    input_model = GetTracesInput
    output_model = GetTracesOutput

    def run(self, params: GetTracesInput) -> GetTracesOutput:
        service = self.ctx.require_service(params.service) if params.service else None
        start, end = self.ctx.telemetry.clamp(params.start, params.end)
        op = params.operation.lower() if params.operation else None

        if params.trace_id:
            one = self.ctx.telemetry.trace(params.trace_id)
            if one is None:
                raise ToolError(f"trace {params.trace_id!r} not found")
            candidates = [one]
        else:
            candidates = self.ctx.telemetry.traces

        matches: list[Trace] = []
        for t in candidates:
            if not params.trace_id and not (start <= t.start <= end):
                continue
            if service and not any(s.service == service for s in t.spans):
                continue
            if op and not any(op in s.operation.lower() for s in t.spans):
                continue
            if params.status and t.status != params.status:
                continue
            if params.min_duration_ms is not None and t.duration_ms < params.min_duration_ms:
                continue
            matches.append(t)

        by_op: dict[tuple[str, str], list[Span]] = {}
        self_by_op: dict[tuple[str, str], list[float]] = {}
        origins: dict[str, int] = {}
        for t in matches:
            self_ms = _self_times(t)
            for s in t.spans:
                by_op.setdefault((s.service, s.operation), []).append(s)
                self_by_op.setdefault((s.service, s.operation), []).append(self_ms[s.span_id])
            origin = _error_origin(t)
            if origin:
                key = f"{origin.service} {origin.operation}"
                origins[key] = origins.get(key, 0) + 1
        breakdown = []
        for (svc, operation), spans in by_op.items():
            d = [s.duration_ms for s in spans]
            breakdown.append(SpanStat(service=svc, operation=operation, count=len(spans),
                                      error_count=sum(s.status == SpanStatus.ERROR for s in spans),
                                      mean_ms=round(mean(d), 2),
                                      mean_self_ms=round(mean(self_by_op[(svc, operation)]), 2),
                                      p50_ms=percentile(d, 50), p99_ms=percentile(d, 99),
                                      max_ms=max(d)))
        breakdown.sort(key=lambda b: (-b.mean_self_ms, b.service, b.operation))

        ordered = matches if params.sort == "start" else sorted(matches, key=lambda t: (-t.duration_ms, t.trace_id))
        page = ordered[: params.limit]
        durations = [t.duration_ms for t in matches]
        return GetTracesOutput(
            total_matches=len(matches),
            returned=len(page),
            truncated=len(matches) > len(page),
            error_count=sum(t.status == SpanStatus.ERROR for t in matches),
            duration_p50_ms=percentile(durations, 50) if durations else None,
            duration_p99_ms=percentile(durations, 99) if durations else None,
            error_origins=dict(sorted(origins.items(), key=lambda kv: (-kv[1], kv[0]))),
            span_breakdown=breakdown,
            traces=[_summarise(t, params.include_spans) for t in page],
        )
