"""Read-only telemetry store: logs, metrics and traces for one dataset.

Holds only agent-visible data. Deployments and topology are deliberately not
kept here: tools read those from the relational store via the repository.
Ground truth is never loaded.

Metrics and traces can come from the dataset itself (default) or from a real
observability backend (Prometheus, the OpenTelemetry Collector); see
:mod:`backend.app.services.backends`. Logs always come from the dataset.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from backend.app.services.backends import FileMetricsBackend, FileTracesBackend, MetricsBackend, TracesBackend
from simulator import generate, get_scenario
from simulator.io import read_dataset
from simulator.models import IncidentDataset, IncidentReport, LogEntry, MetricSeries, TelemetryWindow, Trace


class TelemetryStore:
    def __init__(self, dataset: IncidentDataset, metrics_backend: MetricsBackend | None = None,
                 traces_backend: TracesBackend | None = None):
        metrics_backend = metrics_backend or FileMetricsBackend()
        traces_backend = traces_backend or FileTracesBackend()
        self.dataset_id: str = dataset.scenario_id
        self.window: TelemetryWindow = dataset.window
        self.incident: IncidentReport = dataset.incident
        self.sources: dict[str, str] = {"logs": "file", "metrics": metrics_backend.name,
                                        "traces": traces_backend.name}
        self.logs: list[LogEntry] = sorted(dataset.logs, key=lambda e: (e.timestamp, e.id))
        self.metrics: list[MetricSeries] = metrics_backend.load_metrics(dataset)
        self.traces: list[Trace] = sorted(traces_backend.load_traces(dataset), key=lambda t: (t.start, t.trace_id))
        self._traces_by_id = {t.trace_id: t for t in self.traces}

    @classmethod
    def from_directory(cls, path: Path, **backends) -> TelemetryStore:
        return cls(read_dataset(path), **backends)

    @classmethod
    def from_scenario(cls, scenario_id: str, seed: int | None = None, **backends) -> TelemetryStore:
        dataset, _ground_truth = generate(get_scenario(scenario_id), seed=seed)
        return cls(dataset, **backends)

    # ------------------------------------------------------------------ #
    def trace(self, trace_id: str) -> Trace | None:
        return self._traces_by_id.get(trace_id)

    def metric_series(self, service: str) -> list[MetricSeries]:
        return [m for m in self.metrics if m.service == service]

    def clamp(self, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
        """Fill open ends of a time range with the telemetry window."""
        return start or self.window.start, end or self.window.end
