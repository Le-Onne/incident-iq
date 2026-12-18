"""Against the real Docker Compose stack: Prometheus and the OpenTelemetry Collector return exactly what the
file backends return.

    python -m simulator export-observability
    docker compose -f infrastructure/docker-compose.yml up -d --wait
    PROMETHEUS_URL=http://localhost:9090 OTLP_TRACES_FILE=infrastructure/data/otel-export/traces.jsonl \
        pytest -m integration
"""

import os
import time
from pathlib import Path

import pytest

from backend.app.services import BackendError, OtlpFileTracesBackend, PrometheusMetricsBackend
from backend.app.services.backends import parse_otlp_lines
from tests.conftest import SCENARIO_IDS

pytestmark = pytest.mark.integration

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL")
OTLP_TRACES_FILE = os.environ.get("OTLP_TRACES_FILE")
WAIT_SECONDS = 180


def _wait(check, what: str):
    deadline, last = time.monotonic() + WAIT_SECONDS, None
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except (BackendError, OSError, ValueError) as exc:  # not ready yet
            last = exc
        time.sleep(2)
    pytest.fail(f"timed out waiting for {what}: {last}")


@pytest.mark.skipif(not PROMETHEUS_URL, reason="set PROMETHEUS_URL to test against a running Prometheus")
@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_prometheus_serves_the_backfilled_metrics(generated, sid):
    ds = generated(sid)[0]
    backend = PrometheusMetricsBackend(PROMETHEUS_URL)
    _wait(lambda: backend.load_metrics(ds), f"Prometheus data for {sid}")
    got = {m.id: m for m in backend.load_metrics(ds)}
    want = {m.id: m for m in ds.metrics}
    assert sorted(got) == sorted(want), f"series differ: missing {sorted(set(want) - set(got))[:5]}, "                                         f"extra {sorted(set(got) - set(want))[:5]}"
    for mid, m in want.items():
        g = got[mid]
        assert g.unit == m.unit, (mid, g.unit, m.unit)
        assert len(g.points) == len(m.points), f"{mid}: {len(g.points)} points, expected {len(m.points)}; "                                                f"first {g.points[:2]} vs {m.points[:2]}"
        for a, b in zip(g.points, m.points):
            assert a == b, f"{mid}: got {a}, expected {b}"


@pytest.mark.skipif(not OTLP_TRACES_FILE, reason="set OTLP_TRACES_FILE to test the collector's export")
def test_collector_exports_every_trace(generated):
    path = Path(OTLP_TRACES_FILE)
    expected = {sid: generated(sid)[0] for sid in SCENARIO_IDS}

    def complete() -> bool:
        if not path.exists():
            return False
        with path.open(encoding="utf-8") as fh:
            ids = {t.trace_id for t in parse_otlp_lines(fh)}
        return all(t.trace_id in ids for ds in expected.values() for t in ds.traces)

    _wait(complete, f"the collector to export all traces to {path}")
    # Give the batch processor a moment to flush the last spans of the final traces.
    time.sleep(3)
    backend = OtlpFileTracesBackend(path)
    for sid, ds in expected.items():
        got = {t.trace_id: t for t in backend.load_traces(ds)}
        assert len(got) == len(ds.traces), f"{sid}: {len(got)} traces, expected {len(ds.traces)}"
        for want in ds.traces:
            trace = got[want.trace_id]
            if trace == want:
                continue
            for field in ("root_operation", "start", "duration_ms", "status"):
                assert getattr(trace, field) == getattr(want, field), (sid, want.trace_id, field)
            assert len(trace.spans) == len(want.spans), (sid, want.trace_id, "span count")
            for a, b in zip(trace.spans, want.spans):
                assert a == b, f"{sid} {want.trace_id}: span differs: got {a!r} expected {b!r}"
