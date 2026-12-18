"""Export simulated telemetry in the formats real observability tools ingest.

* Metrics -> OpenMetrics text, backfilled into Prometheus with
  ``promtool tsdb create-blocks-from openmetrics``. Every series becomes
  ``incidentiq_<metric>{scenario, service, unit}``.
* Traces -> OTLP/JSON (``ExportTraceServiceRequest``), one request per line,
  which the OpenTelemetry Collector's ``otlpjsonfile`` receiver reads.

Both are lossless: the backends in :mod:`backend.app.services.backends` read
them back into exactly the same models the file-based store uses.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from simulator.models import IncidentDataset, MetricSeries, SpanStatus, Trace

METRIC_PREFIX = "incidentiq_"
SCENARIO_ATTRIBUTE = "incidentiq.scenario"
SCOPE_NAME = "incidentiq.simulator"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# OTLP status codes
STATUS_UNSET, STATUS_OK, STATUS_ERROR = 0, 1, 2


# --------------------------------------------------------------------------- #
# Metrics: OpenMetrics
# --------------------------------------------------------------------------- #


def prometheus_name(metric: str) -> str:
    return METRIC_PREFIX + metric


def _label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _seconds(ts: datetime) -> str:
    whole = (ts - EPOCH) // timedelta(seconds=1)
    micros = (ts - EPOCH) // timedelta(microseconds=1) - whole * 1_000_000
    return f"{whole}.{micros:06d}".rstrip("0").rstrip(".")


def to_openmetrics(datasets: Iterable[IncidentDataset]) -> str:
    """OpenMetrics text for every metric series of every dataset.

    Samples of one metric family must be contiguous, so series are grouped by
    metric name across datasets; the file ends with ``# EOF``.
    """
    families: dict[str, list[tuple[str, MetricSeries]]] = {}
    for ds in datasets:
        for s in ds.metrics:
            families.setdefault(s.name, []).append((ds.scenario_id, s))
    lines: list[str] = []
    for name in sorted(families):
        full = prometheus_name(name)
        lines.append(f"# TYPE {full} gauge")
        lines.append(f"# HELP {full} IncidentIQ simulated {name}.")
        for scenario_id, s in sorted(families[name], key=lambda it: (it[0], it[1].service)):
            labels = (f'scenario="{_label_value(scenario_id)}",service="{_label_value(s.service)}",'
                      f'unit="{_label_value(s.unit)}"')
            for p in s.points:
                lines.append(f"{full}{{{labels}}} {p.value!r} {_seconds(p.timestamp)}")
    lines.append("# EOF")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Traces: OTLP/JSON
# --------------------------------------------------------------------------- #


def unix_nanos(ts: datetime) -> int:
    return (ts - EPOCH) // timedelta(microseconds=1) * 1000


def _any_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)}


def _attributes(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _any_value(v)} for k, v in attrs.items()]


def trace_to_otlp(trace: Trace, scenario_id: str) -> dict[str, Any]:
    """One ``ExportTraceServiceRequest`` holding every span of ``trace``, grouped by service."""
    by_service: dict[str, list[dict[str, Any]]] = {}
    for span in trace.spans:
        start = unix_nanos(span.start)
        end = start + round(span.duration_ms * 1_000_000)
        otlp_span: dict[str, Any] = {
            "traceId": trace.trace_id,
            "spanId": span.span_id,
            "name": span.operation,
            "kind": 2 if span.parent_span_id is None else 1,  # SERVER for the root, INTERNAL otherwise
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _attributes(span.attributes),
            "status": {"code": STATUS_ERROR if span.status == SpanStatus.ERROR else STATUS_OK},
        }
        if span.parent_span_id:
            otlp_span["parentSpanId"] = span.parent_span_id
        by_service.setdefault(span.service, []).append(otlp_span)
    return {"resourceSpans": [
        {
            "resource": {"attributes": _attributes({"service.name": service, SCENARIO_ATTRIBUTE: scenario_id})},
            "scopeSpans": [{"scope": {"name": SCOPE_NAME}, "spans": spans}],
        }
        for service, spans in by_service.items()
    ]}


def to_otlp_lines(dataset: IncidentDataset) -> Iterator[str]:
    for trace in dataset.traces:
        yield json.dumps(trace_to_otlp(trace, dataset.scenario_id), separators=(",", ":"))


# --------------------------------------------------------------------------- #
# Files for the Docker Compose stack
# --------------------------------------------------------------------------- #

PROMETHEUS_IMPORT = Path("prometheus-import") / "metrics.om"
OTEL_IMPORT_DIR = Path("otel-import")


def write_observability_files(datasets: list[IncidentDataset], out_dir: Path) -> dict[str, Path]:
    """Write the Prometheus backfill file and one OTLP file per scenario under ``out_dir``."""
    out_dir = Path(out_dir)
    metrics_path = out_dir / PROMETHEUS_IMPORT
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    metrics_path.write_text(to_openmetrics(datasets), encoding="utf-8", newline="\n")
    otel_dir = out_dir / OTEL_IMPORT_DIR
    otel_dir.mkdir(parents=True, exist_ok=True)
    written = {"metrics": metrics_path}
    for ds in datasets:
        path = otel_dir / f"{ds.scenario_id}.jsonl"
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            for line in to_otlp_lines(ds):
                fh.write(line + "\n")
        written[ds.scenario_id] = path
    return written
