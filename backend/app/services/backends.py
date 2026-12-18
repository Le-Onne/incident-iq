"""Where metrics and traces come from.

The investigation tools always see :class:`~simulator.models.MetricSeries` and
:class:`~simulator.models.Trace` objects. These backends decide where those
are read from:

* ``file`` (default): straight from the generated dataset. No services needed;
  this is what the unit tests use.
* ``prometheus``: metrics queried from Prometheus with ``/api/v1/query_range``
  (data backfilled by ``python -m simulator export-observability`` and the
  Docker Compose stack).
* ``otlp``: traces read from the JSON file the OpenTelemetry Collector's file
  exporter writes.

Select them with ``METRICS_BACKEND`` / ``PROMETHEUS_URL`` and
``TRACES_BACKEND`` / ``OTLP_TRACES_FILE``, or the CLI flags of the same name.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from simulator.export import METRIC_PREFIX, SCENARIO_ATTRIBUTE, STATUS_ERROR
from simulator.models import IncidentDataset, MetricPoint, MetricSeries, Span, SpanStatus, Trace

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DEFAULT_PROMETHEUS_URL = "http://localhost:9090"
DEFAULT_OTLP_TRACES_FILE = "infrastructure/data/otel-export/traces.jsonl"


class BackendError(RuntimeError):
    """A telemetry backend could not be reached or returned something unusable."""


class MetricsBackend(Protocol):
    name: str

    def load_metrics(self, dataset: IncidentDataset) -> list[MetricSeries]: ...


class TracesBackend(Protocol):
    name: str

    def load_traces(self, dataset: IncidentDataset) -> list[Trace]: ...


# --------------------------------------------------------------------------- #
# File (dataset) backends
# --------------------------------------------------------------------------- #


class FileMetricsBackend:
    name = "file"

    def load_metrics(self, dataset: IncidentDataset) -> list[MetricSeries]:
        return list(dataset.metrics)


class FileTracesBackend:
    name = "file"

    def load_traces(self, dataset: IncidentDataset) -> list[Trace]:
        return list(dataset.traces)


# --------------------------------------------------------------------------- #
# Prometheus
# --------------------------------------------------------------------------- #

Fetch = Callable[[str], dict[str, Any]]


def _http_get_json(url: str, timeout: float = 15.0) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - URL comes from configuration
            return json.loads(resp.read().decode("utf-8"))
    except OSError as exc:
        raise BackendError(f"could not reach Prometheus at {url.split('/api/')[0]}: {exc}") from exc


@dataclass
class PrometheusMetricsBackend:
    """Reads the ``incidentiq_*`` series of one scenario over the dataset's window."""

    url: str = DEFAULT_PROMETHEUS_URL
    fetch: Fetch = field(default=_http_get_json, repr=False)
    name: str = "prometheus"

    def query_url(self, dataset: IncidentDataset) -> str:
        window = dataset.window
        step = window.resolution_seconds
        last = window.end - timedelta(seconds=step)  # the last sample sits one step before the window end
        params = {
            "query": f'{{__name__=~"{METRIC_PREFIX}.+",scenario="{dataset.scenario_id}"}}',
            "start": _unix(window.start),
            "end": _unix(last),
            "step": f"{step}s",
        }
        return f"{self.url.rstrip('/')}/api/v1/query_range?{urllib.parse.urlencode(params)}"

    def load_metrics(self, dataset: IncidentDataset) -> list[MetricSeries]:
        body = self.fetch(self.query_url(dataset))
        if body.get("status") != "success":
            raise BackendError(f"Prometheus query failed: {body.get('errorType')}: {body.get('error')}")
        series: list[MetricSeries] = []
        for item in body["data"]["result"]:
            labels = item["metric"]
            name = labels["__name__"][len(METRIC_PREFIX):]
            service = labels["service"]
            points = [MetricPoint(timestamp=_from_unix(ts), value=float(v)) for ts, v in item["values"]]
            series.append(MetricSeries(id=f"{service}:{name}", service=service, name=name,
                                       unit=labels.get("unit", ""), points=points))
        if not series:
            raise BackendError(f"Prometheus has no incidentiq_* series for scenario {dataset.scenario_id!r}; "
                               "run `python -m simulator export-observability` and restart the stack")
        # Same order as the generated dataset: by service as declared, then metric name as declared.
        order = {m.id: i for i, m in enumerate(dataset.metrics)}
        series.sort(key=lambda s: (order.get(s.id, len(order)), s.id))
        return series


def _unix(ts: datetime) -> str:
    return f"{(ts - EPOCH).total_seconds():.3f}"


def _from_unix(value: float | str) -> datetime:
    millis = round(float(value) * 1000)
    return EPOCH + timedelta(milliseconds=millis)


# --------------------------------------------------------------------------- #
# OTLP/JSON file written by the OpenTelemetry Collector
# --------------------------------------------------------------------------- #


def _attr_value(value: dict[str, Any]) -> Any:
    if "stringValue" in value:
        return value["stringValue"]
    if "boolValue" in value:
        return bool(value["boolValue"])
    if "intValue" in value:
        return int(value["intValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    if "arrayValue" in value:
        return [_attr_value(v) for v in value["arrayValue"].get("values", [])]
    return None


# Added by the collector's file receiver, not by the application.
_RECEIVER_ATTRIBUTES = {"log.file.name", "log.file.path"}


def _attrs(items: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    return {a["key"]: _attr_value(a.get("value", {})) for a in items or [] if a["key"] not in _RECEIVER_ATTRIBUTES}


def _from_nanos(value: str | int) -> datetime:
    return EPOCH + timedelta(microseconds=int(value) // 1000)


@dataclass
class _RawSpan:
    order: int
    trace_id: str
    span: Span


def parse_otlp_lines(lines: Iterable[str], scenario_id: str | None = None) -> list[Trace]:
    """Rebuild traces from OTLP/JSON lines (as written by the collector's file exporter).

    Spans seen more than once (the collector re-reads its input after a restart) are de-duplicated.
    Only resources tagged with ``incidentiq.scenario == scenario_id`` are kept when it is given.
    """
    spans: dict[tuple[str, str], _RawSpan] = {}
    n = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        payload = json.loads(line)
        for rs in payload.get("resourceSpans", []):
            resource = _attrs(rs.get("resource", {}).get("attributes"))
            if scenario_id is not None and resource.get(SCENARIO_ATTRIBUTE) != scenario_id:
                continue
            service = resource.get("service.name", "unknown")
            for ss in rs.get("scopeSpans", []):
                for s in ss.get("spans", []):
                    trace_id, span_id = s["traceId"].lower(), s["spanId"].lower()
                    if (trace_id, span_id) in spans:
                        continue
                    start_ns, end_ns = int(s["startTimeUnixNano"]), int(s["endTimeUnixNano"])
                    status = s.get("status", {}).get("code", 0)
                    if isinstance(status, str):  # some encoders write the enum name
                        status = STATUS_ERROR if status.endswith("ERROR") else 0
                    span = Span(
                        span_id=span_id,
                        parent_span_id=(s.get("parentSpanId") or "").lower() or None,
                        service=service,
                        operation=s["name"],
                        start=_from_nanos(start_ns),
                        duration_ms=round((end_ns - start_ns) / 1_000_000, 2),
                        status=SpanStatus.ERROR if status == STATUS_ERROR else SpanStatus.OK,
                        attributes=_attrs(s.get("attributes")),
                    )
                    spans[(trace_id, span_id)] = _RawSpan(n, trace_id, span)
                    n += 1

    by_trace: dict[str, list[_RawSpan]] = {}
    for raw in spans.values():
        by_trace.setdefault(raw.trace_id, []).append(raw)
    traces: list[Trace] = []
    for trace_id, raws in by_trace.items():
        children: dict[str | None, list[_RawSpan]] = {}
        ids = {r.span.span_id for r in raws}
        for r in raws:
            parent = r.span.parent_span_id if r.span.parent_span_id in ids else None
            children.setdefault(parent, []).append(r)
        for kids in children.values():
            kids.sort(key=lambda r: (r.span.start, r.order))
        roots = children.get(None, [])
        if not roots:
            continue
        ordered: list[Span] = []

        def visit(r: _RawSpan) -> None:
            ordered.append(r.span)
            for c in children.get(r.span.span_id, []):
                visit(c)

        for root in roots:
            visit(root)
        root = roots[0].span
        traces.append(Trace(trace_id=trace_id, root_operation=root.operation, start=root.start,
                            duration_ms=root.duration_ms, status=root.status, spans=ordered))
    traces.sort(key=lambda t: (t.start, t.trace_id))
    return traces


@dataclass
class OtlpFileTracesBackend:
    path: Path = Path(DEFAULT_OTLP_TRACES_FILE)
    name: str = "otlp"

    def load_traces(self, dataset: IncidentDataset) -> list[Trace]:
        path = Path(self.path)
        if not path.exists():
            raise BackendError(f"OTLP traces file {path} does not exist; is the OpenTelemetry Collector running?")
        with path.open(encoding="utf-8") as fh:
            traces = parse_otlp_lines(fh, dataset.scenario_id)
        if not traces:
            raise BackendError(f"no traces for scenario {dataset.scenario_id!r} in {path}")
        return traces


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #

METRICS_BACKENDS = ("file", "prometheus")
TRACES_BACKENDS = ("file", "otlp")


def metrics_backend(kind: str | None = None, url: str | None = None) -> MetricsBackend:
    kind = (kind or os.environ.get("METRICS_BACKEND") or "file").lower()
    if kind == "file":
        return FileMetricsBackend()
    if kind == "prometheus":
        return PrometheusMetricsBackend(url or os.environ.get("PROMETHEUS_URL") or DEFAULT_PROMETHEUS_URL)
    raise ValueError(f"unknown metrics backend {kind!r}; choose one of {METRICS_BACKENDS}")


def traces_backend(kind: str | None = None, path: str | Path | None = None) -> TracesBackend:
    kind = (kind or os.environ.get("TRACES_BACKEND") or "file").lower()
    if kind == "file":
        return FileTracesBackend()
    if kind == "otlp":
        return OtlpFileTracesBackend(Path(path or os.environ.get("OTLP_TRACES_FILE") or DEFAULT_OTLP_TRACES_FILE))
    raise ValueError(f"unknown traces backend {kind!r}; choose one of {TRACES_BACKENDS}")
