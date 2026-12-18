"""Cross-cutting tool behaviour: specs, the agent-facing envelope, validation and data isolation."""

import json

import pytest

from backend.app.database import DatasetNotLoaded, IncidentRepository, init_schema, make_engine, session_factory
from backend.app.database.__main__ import main as db_cli
from backend.app.services import TelemetryStore
from backend.app.tools import TOOL_CLASSES, ToolContext, build_tools, tool_specs
from simulator.io import GROUND_TRUTH_FILE, write_dataset
from simulator import SCENARIOS

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"
EXPECTED_TOOLS = {"search_logs", "get_metrics", "get_traces", "get_deployments", "get_service_dependencies",
                  "get_incident_history", "correlate_signals"}


def test_all_tools_with_json_schemas():
    specs = tool_specs()
    assert {s["name"] for s in specs} == EXPECTED_TOOLS
    for spec in specs:
        assert len(spec["description"]) > 40
        assert spec["input_schema"]["type"] == "object"
        assert spec["input_schema"].get("additionalProperties") is False
    json.dumps(specs)


def test_invoke_returns_a_json_envelope(tools_for):
    result = tools_for(DB)["search_logs"].invoke({"service": "payment-service", "min_level": "ERROR", "limit": 2})
    assert result.ok and result.error is None and result.tool == "search_logs"
    assert len(result.data["logs"]) == 2
    json.dumps(result.model_dump(mode="json"))


@pytest.mark.parametrize("arguments, fragment", [
    ({"service": "billing-service"}, "unknown service"),
    ({"limit": 0}, "limit"),
    ({"bogus": 1}, "bogus"),
    ({"start": "2026-03-10T14:00:00Z", "end": "2026-03-10T13:00:00Z"}, "start must not be after end"),
    ({"min_level": "FATAL"}, "min_level"),
])
def test_bad_calls_become_errors_not_exceptions(tools_for, arguments, fragment):
    result = tools_for(DB)["search_logs"].invoke(arguments)
    assert not result.ok and result.data is None
    assert fragment in result.error


def test_naive_times_are_read_as_utc(tools_for):
    tool = tools_for(DB)["search_logs"]
    naive = tool.invoke({"start": "2026-03-10T13:50:00", "end": "2026-03-10T13:55:00"})
    aware = tool.invoke({"start": "2026-03-10T15:50:00+02:00", "end": "2026-03-10T13:55:00Z"})
    assert naive.ok and naive.data["total_matches"] == aware.data["total_matches"] > 0


def test_service_names_are_normalised(tools_for):
    out = tools_for(DB)["get_metrics"](service="  Payment-Service ", metrics=["error_rate"])
    assert out.service == "payment-service"


@pytest.mark.parametrize("sid", [DB, DEPLOY])
def test_no_ground_truth_reaches_tool_output(tools_for, generated, sid):
    _, truth = generated(sid)
    tools = tools_for(sid)
    outputs = [
        tools["search_logs"].invoke({"limit": 500}),
        tools["search_logs"].invoke({"min_level": "WARN", "limit": 500}),
        tools["get_traces"].invoke({"status": "ERROR", "limit": 100}),
        tools["get_deployments"].invoke({"limit": 200}),
        tools["get_incident_history"].invoke({"limit": 50}),
        *(tools["get_metrics"].invoke({"service": svc}) for svc in tools["get_metrics"].ctx.known_services),
        *(tools["get_service_dependencies"].invoke({"service": svc, "depth": 5})
          for svc in tools["get_metrics"].ctx.known_services),
    ]
    assert all(r.ok for r in outputs)
    blob = json.dumps([r.model_dump(mode="json") for r in outputs])
    for signal in truth.signals:
        assert signal.key not in blob
    for word in ("signal_key", "ground_truth", "root_cause\"", "distractor"):
        assert word not in blob


def test_telemetry_from_disk_never_reads_ground_truth(tmp_path, generated):
    ds, truth = generated(DEPLOY)
    path = write_dataset(ds, truth, tmp_path)
    (path / GROUND_TRUTH_FILE).write_text("not json, and must never be opened")
    store = TelemetryStore.from_directory(path)
    assert {e.id for e in store.logs} == {e.id for e in ds.logs}
    assert len(store.traces) == len(ds.traces) and len(store.metrics) == len(ds.metrics)
    assert store.incident == ds.incident


def test_context_requires_a_loaded_dataset(generated):
    engine = make_engine("sqlite://")
    init_schema(engine)
    repo = IncidentRepository(session_factory(engine))
    with pytest.raises(DatasetNotLoaded):
        ToolContext(TelemetryStore(generated(DB)[0]), repo)
    repo.load_dataset(generated(DB)[0])
    assert set(build_tools(ToolContext(TelemetryStore(generated(DB)[0]), repo))) == EXPECTED_TOOLS
    assert len(TOOL_CLASSES) == 7


def test_database_cli_loads_everything(tmp_path, capsys):
    url = f"sqlite:///{(tmp_path / 'cli.db').as_posix()}"
    assert db_cli(["--url", url, "load", "--all"]) == 0
    assert db_cli(["--url", url, "list"]) == 0
    out = capsys.readouterr().out
    assert DB in out and DEPLOY in out and "incident history: 8 incidents" in out
    engine = make_engine(url)
    repo = IncidentRepository(session_factory(engine))
    assert repo.dataset_ids() == sorted(SCENARIOS)
    engine.dispose()
