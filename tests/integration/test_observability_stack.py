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
    assert backend.load_metrics(ds) == ds.metrics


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
        assert backend.load_traces(ds) == ds.traces, sid
