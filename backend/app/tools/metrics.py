"""get_metrics: a service's time series with summary statistics and change detection."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from backend.app.tools._stats import mean, pct_change, std
from backend.app.tools.base import BaseTool, TimeRangeInput, ToolError, ToolOutput
from simulator.models import MetricPoint

MIN_SEGMENT = 5  # points on each side of a candidate change point


class GetMetricsInput(TimeRangeInput):
    service: str = Field(description="Service or component, e.g. payment-service or postgres-primary.")
    metrics: list[str] | None = Field(
        None, description="Metric names to return, e.g. ['error_rate', 'db_pool_in_use']. Omit for all.")
    split_at: datetime | None = Field(
        None, description="Compare the mean before vs. from this time onward (e.g. the suspected onset).")
    include_points: bool = Field(False, description="Include the raw 1-minute points.")


class MetricStats(ToolOutput):
    count: int
    min: float
    max: float
    mean: float
    first: float
    last: float


class MetricShift(ToolOutput):
    at: datetime
    before_mean: float
    after_mean: float
    change_pct: float | None = Field(description="Relative change in percent; null if the before mean is 0.")
    shift_sigma: float | None = Field(
        description="Change in mean divided by the series' pooled standard deviation. Above ~3 is a real shift; "
                    "null when the series is perfectly flat.")


class MetricSummary(ToolOutput):
    id: str
    service: str
    name: str
    unit: str
    stats: MetricStats
    split: MetricShift | None = None
    largest_shift: MetricShift | None = Field(
        None, description="The point where the mean changes the most (simple change-point detection).")
    points: list[MetricPoint] | None = None


class GetMetricsOutput(ToolOutput):
    service: str
    start: datetime
    end: datetime
    available_metrics: list[str]
    series: list[MetricSummary]


def _shift(points: list[MetricPoint], idx: int) -> MetricShift:
    before = [p.value for p in points[:idx]]
    after = [p.value for p in points[idx:]]
    b, a = mean(before), mean(after)
    pooled = ((std(before) ** 2 + std(after) ** 2) / 2) ** 0.5
    sigma = round((a - b) / pooled, 1) if pooled > 0 else None
    return MetricShift(at=points[idx].timestamp, before_mean=round(b, 2), after_mean=round(a, 2),
                       change_pct=pct_change(b, a), shift_sigma=sigma)


def _largest_shift(points: list[MetricPoint]) -> MetricShift | None:
    n = len(points)
    if n < 2 * MIN_SEGMENT:
        return None
    prefix = [0.0]
    for p in points:
        prefix.append(prefix[-1] + p.value)
    best_idx, best = None, 0.0
    for i in range(MIN_SEGMENT, n - MIN_SEGMENT + 1):
        diff = abs((prefix[n] - prefix[i]) / (n - i) - prefix[i] / i)
        if diff > best:
            best_idx, best = i, diff
    return _shift(points, best_idx) if best_idx is not None else None


class GetMetricsTool(BaseTool[GetMetricsInput, GetMetricsOutput]):
    name = "get_metrics"
    description = (
        "Get 1-minute metric series for one service or component (request rate, error rate, latency, CPU, "
        "memory, DB pool usage and wait, database connections, queue depth and lag). Each series comes with "
        "min/max/mean, an optional before/after comparison at split_at, and the largest detected shift in level."
    )
    input_model = GetMetricsInput
    output_model = GetMetricsOutput

    def run(self, params: GetMetricsInput) -> GetMetricsOutput:
        service = self.ctx.require_service(params.service)
        start, end = self.ctx.telemetry.clamp(params.start, params.end)
        all_series = self.ctx.telemetry.metric_series(service)
        available = [s.name for s in all_series]
        if params.metrics:
            unknown = [m for m in params.metrics if m not in available]
            if unknown:
                raise ToolError(f"unknown metric(s) {unknown} for {service}; available: {', '.join(available)}")
            wanted = set(params.metrics)
            all_series = [s for s in all_series if s.name in wanted]

        out: list[MetricSummary] = []
        for s in all_series:
            pts = [p for p in s.points if start <= p.timestamp <= end]
            if not pts:
                continue
            values = [p.value for p in pts]
            stats = MetricStats(count=len(pts), min=min(values), max=max(values), mean=round(mean(values), 2),
                                first=values[0], last=values[-1])
            split = None
            if params.split_at:
                idx = next((i for i, p in enumerate(pts) if p.timestamp >= params.split_at), len(pts))
                if 0 < idx < len(pts):
                    split = _shift(pts, idx)
            out.append(MetricSummary(id=s.id, service=s.service, name=s.name, unit=s.unit, stats=stats, split=split,
                                     largest_shift=_largest_shift(pts),
                                     points=pts if params.include_points else None))
        return GetMetricsOutput(service=service, start=start, end=end, available_metrics=available, series=out)
