"""correlate_signals: one cross-service timeline of what changed first.

Merges four kinds of events, across every service, into a single time-ordered
list:

* ``deployment``: deploys inside the time range;
* ``metric_shift``: a series leaves its baseline (first 3 consecutive points
  beyond the noise band) and, if it does, when it returned;
* ``log_pattern``: the first appearance of each frequent WARN/ERROR message
  template per service;
* ``trace_errors``: the first failing trace for each error origin.

The point is ordering: the earliest anomaly in a causal chain is usually closer
to the root cause than the loudest one, and a distractor often turns out to
start (or end) at the wrong time.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from backend.app.tools._stats import mean, std
from backend.app.tools.base import BaseTool, TimeRangeInput, ToolOutput
from backend.app.tools.logs import LEVEL_ORDER, message_pattern
from backend.app.tools.traces import _error_origin
from simulator.models import LogLevel, MetricPoint, SpanStatus

CONSECUTIVE = 3  # points beyond the band before a shift counts
RECOVERY = 5  # points back inside the band before it counts as recovered
MIN_RELATIVE = 0.15  # the band is at least +/-15% of the baseline mean

EventKind = Literal["deployment", "metric_shift", "log_pattern", "trace_errors"]


class CorrelateSignalsInput(TimeRangeInput):
    services: list[str] | None = Field(None, description="Limit to these services. Omit for every component.")
    sensitivity: float = Field(
        4.0, ge=2.0, le=10.0,
        description="Width of the normal band in baseline standard deviations. Higher = only larger shifts.")
    baseline_minutes: int = Field(
        15, ge=5, le=60, description="How many minutes at the start of the range define 'normal' for metrics.")
    log_patterns_per_service: int = Field(3, ge=0, le=10,
                                          description="Most frequent WARN/ERROR templates reported per service.")
    kinds: list[EventKind] | None = Field(None, description="Only these event kinds. Omit for all.")


class CorrelationEvent(ToolOutput):
    at: datetime
    kind: EventKind
    service: str
    id: str = Field(description="A record that shows the event: deployment, metric series, log or trace id.")
    summary: str
    count: int | None = Field(None, description="Log lines or failing traces matching this event in the range.")
    recovered_at: datetime | None = Field(None, description="Metric shifts only: when the series returned to normal.")


class CorrelateSignalsOutput(ToolOutput):
    start: datetime
    end: datetime
    first_anomaly_by_service: dict[str, datetime] = Field(
        description="Earliest metric shift, WARN/ERROR pattern or failing trace per service, earliest first "
                    "(deployments excluded).")
    events: list[CorrelationEvent] = Field(description="Every event, oldest first.")


def _metric_shift(points: list[MetricPoint], baseline_n: int, k: float):
    """Return (onset index, recovery index or None, baseline mean, peak value), or None if no shift."""
    if len(points) < baseline_n + CONSECUTIVE:
        return None
    base = [p.value for p in points[:baseline_n]]
    mu, sd = mean(base), std(base)
    band = max(k * sd, MIN_RELATIVE * abs(mu), 1e-9)
    outside = [abs(p.value - mu) > band for p in points]
    onset = next((i for i in range(baseline_n, len(points) - CONSECUTIVE + 1)
                  if all(outside[i:i + CONSECUTIVE])), None)
    if onset is None:
        return None
    recovery = next((j for j in range(onset + CONSECUTIVE, len(points) - RECOVERY + 1)
                     if not any(outside[j:j + RECOVERY])), None)
    window = points[onset:recovery] if recovery is not None else points[onset:]
    peak = max(window, key=lambda p: abs(p.value - mu)).value
    return onset, recovery, mu, peak


def _fmt(value: float) -> str:
    return f"{value:.0f}" if abs(value) >= 100 else f"{value:.2f}".rstrip("0").rstrip(".")


class CorrelateSignalsTool(BaseTool[CorrelateSignalsInput, CorrelateSignalsOutput]):
    name = "correlate_signals"
    description = (
        "Build one time-ordered, cross-service timeline: in-range deployments, metric series leaving their "
        "baseline (and when they recovered), the first appearance of frequent WARN/ERROR log templates per "
        "service, and the first failing trace per error origin. Use it early to see which service changed first "
        "and to check whether a suspicious event starts before or after the symptoms."
    )
    input_model = CorrelateSignalsInput
    output_model = CorrelateSignalsOutput

    def run(self, params: CorrelateSignalsInput) -> CorrelateSignalsOutput:
        tel = self.ctx.telemetry
        start, end = tel.clamp(params.start, params.end)
        services = ([self.ctx.require_service(s) for s in params.services] if params.services
                    else list(self.ctx.known_services))
        wanted = set(services)
        kinds = set(params.kinds or ("deployment", "metric_shift", "log_pattern", "trace_errors"))
        events: list[CorrelationEvent] = []

        if "deployment" in kinds:
            for d in self.ctx.repository.list_deployments(self.ctx.dataset_id, start=start, end=end):
                if d.service in wanted:
                    events.append(CorrelationEvent(
                        at=d.timestamp, kind="deployment", service=d.service, id=d.id,
                        summary=f"{d.service} {d.previous_version} -> {d.version}: {d.change_summary}"))

        if "metric_shift" in kinds:
            for service in services:
                for s in tel.metric_series(service):
                    pts = [p for p in s.points if start <= p.timestamp <= end]
                    found = _metric_shift(pts, min(params.baseline_minutes, max(5, len(pts) // 3)),
                                          params.sensitivity)
                    if not found:
                        continue
                    onset, recovery, mu, peak = found
                    direction = "up" if peak > mu else "down"
                    summary = f"{s.name} {direction}: baseline {_fmt(mu)} -> peak {_fmt(peak)} {s.unit}"
                    recovered_at = pts[recovery].timestamp if recovery is not None else None
                    summary += f", back to normal at {recovered_at:%H:%M}" if recovered_at else ", not recovered"
                    events.append(CorrelationEvent(at=pts[onset].timestamp, kind="metric_shift", service=service,
                                                   id=s.id, summary=summary, recovered_at=recovered_at))

        if "log_pattern" in kinds and params.log_patterns_per_service:
            groups: dict[tuple[str, str], list] = {}
            for log in tel.logs:
                if (log.service in wanted and start <= log.timestamp <= end
                        and LEVEL_ORDER[log.level] >= LEVEL_ORDER[LogLevel.WARN]):
                    groups.setdefault((log.service, message_pattern(log.message)), []).append(log)
            per_service: dict[str, list[tuple[str, list]]] = {}
            for (service, pattern), logs in groups.items():
                per_service.setdefault(service, []).append((pattern, logs))
            for service, items in per_service.items():
                items.sort(key=lambda it: (-len(it[1]), it[1][0].timestamp, it[0]))
                for pattern, logs in items[: params.log_patterns_per_service]:
                    first = logs[0]
                    level = max((lg.level for lg in logs), key=lambda lv: LEVEL_ORDER[lv]).value
                    events.append(CorrelationEvent(at=first.timestamp, kind="log_pattern", service=service,
                                                   id=first.id, count=len(logs),
                                                   summary=f"{level}: {pattern}"))

        if "trace_errors" in kinds:
            origins: dict[tuple[str, str], list] = {}
            for t in tel.traces:
                if t.status != SpanStatus.ERROR or not (start <= t.start <= end):
                    continue
                origin = _error_origin(t)
                if origin and origin.service in wanted:
                    origins.setdefault((origin.service, origin.operation), []).append((t, origin))
            for (service, operation), items in origins.items():
                trace, origin = items[0]
                detail = ", ".join(x for x in (origin.error_type, f"HTTP {origin.http_status}"
                                               if origin.http_status else None) if x)
                events.append(CorrelationEvent(
                    at=trace.start, kind="trace_errors", service=service, id=trace.trace_id, count=len(items),
                    summary=f"failing traces originate in {service} {operation}" + (f" ({detail})" if detail else "")))

        order = {"deployment": 0, "metric_shift": 1, "trace_errors": 2, "log_pattern": 3}
        events.sort(key=lambda e: (e.at, order[e.kind], e.service, e.id))
        first: dict[str, datetime] = {}
        for e in events:
            if e.kind != "deployment" and e.service not in first:
                first[e.service] = e.at
        return CorrelateSignalsOutput(start=start, end=end, first_anomaly_by_service=first, events=events)
