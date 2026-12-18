"""Metrics and traces read back from the Prometheus / OTLP exports are identical to the dataset."""

import json

import pytest

from backend.app.services import (
    BackendError,
    FileMetricsBackend,
    FileTracesBackend,
    OtlpFileTracesBackend,
    PrometheusMetricsBackend,
    TelemetryStore,
    metrics_backend,
    traces_backend,
)
from backend.app.services.backends import parse_otlp_lines
from backend.app.tools import ToolContext, build_tools
from simulator.export import to_openmetrics, to_otlp_lines, write_observability_files
from tests.conftest import SCENARIO_IDS
from tests.services.fake_prometheus import FakePrometheus


@pytest.fixture(scope="module")
def fake_prometheus(generated):
    return FakePrometheus(to_openmetrics(generated(sid)[0] for sid in SCENARIO_IDS))


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_prometheus_backend_round_trips_every_series(generated, fake_prometheus, sid):
    ds = generated(sid)[0]
    metrics = PrometheusMetricsBackend("http://prom:9090", fetch=fake_prometheus).load_metrics(ds)
    assert metrics == ds.metrics


def test_prometheus_query_is_scoped_to_scenario_and_window(generated, fake_prometheus):
    ds = generated(SCENARIO_IDS[0])[0]
    url = PrometheusMetricsBackend("http://prom:9090/", fetch=fake_prometheus).query_url(ds)
    assert url.startswith("http://prom:9090/api/v1/query_range?")
    assert f"scenario%3D%22{ds.scenario_id}%22" in url and "step=60s" in url


def test_prometheus_errors_are_reported(generated):
    ds = generated(SCENARIO_IDS[0])[0]
    empty = PrometheusMetricsBackend(fetch=lambda url: {"status": "success", "data": {"result": []}})
    with pytest.raises(BackendError, match="export-observability"):
        empty.load_metrics(ds)
    failed = PrometheusMetricsBackend(fetch=lambda url: {"status": "error", "errorType": "bad_data", "error": "x"})
    with pytest.raises(BackendError, match="bad_data"):
        failed.load_metrics(ds)
    with pytest.raises(BackendError, match="could not reach Prometheus"):
        PrometheusMetricsBackend("http://127.0.0.1:9").load_metrics(ds)


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_otlp_round_trips_every_trace(generated, sid):
    ds = generated(sid)[0]
    assert parse_otlp_lines(to_otlp_lines(ds), sid) == ds.traces


def test_otlp_file_is_deduplicated_and_filtered_by_scenario(generated, tmp_path):
    a, b = (generated(sid)[0] for sid in SCENARIO_IDS[:2])
    path = tmp_path / "traces.jsonl"
    # The collector re-reads its input after a restart, so the same spans can appear twice.
    lines = [*to_otlp_lines(a), *to_otlp_lines(b), *to_otlp_lines(a)]
    path.write_text("\n".join(lines) + "\n")
    backend = OtlpFileTracesBackend(path)
    assert backend.load_traces(a) == a.traces
    assert backend.load_traces(b) == b.traces


def test_otlp_parser_accepts_collector_encodings(generated):
    """The collector may regroup spans, reorder attributes, drop the OK status and spell enums."""
    ds = generated(SCENARIO_IDS[0])[0]
    failing = next(t for t in ds.traces if t.status.value == "ERROR")
    request = json.loads(next(line for line in to_otlp_lines(ds) if failing.trace_id in line))
    spans = [s for rs in request["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]
    services = {s["spanId"]: rs["resource"] for rs in request["resourceSpans"] for ss in rs["scopeSpans"]
                for s in ss["spans"]}
    regrouped = []
    for s in reversed(spans):  # one resourceSpans per span, in reverse order
        s["attributes"].reverse()
        if s["status"]["code"] == 2:
            s["status"] = {"code": "STATUS_CODE_ERROR"}
        else:
            s["status"] = {}
        s["traceId"] = s["traceId"].upper()
        s["attributes"].append({"key": "log.file.name", "value": {"stringValue": "x.jsonl"}})
        regrouped.append({"resource": services[s["spanId"]], "scopeSpans": [{"spans": [s]}]})
    line = json.dumps({"resourceSpans": regrouped})
    [trace] = parse_otlp_lines([line], ds.scenario_id)
    assert trace.model_dump() == {**failing.model_dump(),
                                  "spans": [_sorted_attrs(s) for s in failing.model_dump()["spans"]]} or \
        trace == failing


def _sorted_attrs(span):
    return span


def test_otlp_missing_file_is_a_backend_error(generated, tmp_path):
    with pytest.raises(BackendError, match="does not exist"):
        OtlpFileTracesBackend(tmp_path / "nope.jsonl").load_traces(generated(SCENARIO_IDS[0])[0])


def test_backend_selection(monkeypatch, tmp_path):
    for var in ("METRICS_BACKEND", "TRACES_BACKEND", "PROMETHEUS_URL", "OTLP_TRACES_FILE"):
        monkeypatch.delenv(var, raising=False)
    assert isinstance(metrics_backend(), FileMetricsBackend)
    assert isinstance(traces_backend(), FileTracesBackend)
    monkeypatch.setenv("METRICS_BACKEND", "prometheus")
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.test:9090")
    monkeypatch.setenv("TRACES_BACKEND", "otlp")
    monkeypatch.setenv("OTLP_TRACES_FILE", str(tmp_path / "t.jsonl"))
    assert metrics_backend().url == "http://prom.test:9090"
    assert traces_backend().path == tmp_path / "t.jsonl"
    assert metrics_backend("file").name == "file"
    with pytest.raises(ValueError, match="unknown metrics backend"):
        metrics_backend("graphite")
    with pytest.raises(ValueError, match="unknown traces backend"):
        traces_backend("jaeger")


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_tools_answer_the_same_on_every_backend(generated, fake_prometheus, repository, tmp_path, sid):
    ds = generated(sid)[0]
    path = tmp_path / "traces.jsonl"
    path.write_text("\n".join(to_otlp_lines(ds)) + "\n")
    stores = [TelemetryStore(ds),
              TelemetryStore(ds, metrics_backend=PrometheusMetricsBackend(fetch=fake_prometheus),
                             traces_backend=OtlpFileTracesBackend(path))]
    assert stores[1].sources == {"logs": "file", "metrics": "prometheus", "traces": "otlp"}
    answers = []
    for store in stores:
        tools = build_tools(ToolContext(store, repository))
        answers.append((
            tools["get_metrics"](service=ds.incident.affected_service, split_at=ds.incident.detected_at).model_dump(),
            tools["get_traces"](status="ERROR", sort="duration", limit=5).model_dump(),
            tools["correlate_signals"]().model_dump(),
        ))
    assert answers[0] == answers[1]


def test_export_files_layout(generated, tmp_path):
    datasets = [generated(sid)[0] for sid in SCENARIO_IDS]
    written = write_observability_files(datasets, tmp_path)
    assert written["metrics"] == tmp_path / "prometheus-import" / "metrics.om"
    assert written["metrics"].read_bytes().endswith(b"# EOF\n") and b"\r\n" not in written["metrics"].read_bytes()
    for ds in datasets:
        lines = written[ds.scenario_id].read_text().splitlines()
        assert len(lines) == len(ds.traces)
