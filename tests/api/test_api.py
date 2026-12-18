"""The HTTP API in demo mode: no Claude calls, real tools on the simulated data."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from backend.app.api import ApiSettings, IncidentService, create_app


@pytest.fixture(scope="module")
def service():
    svc = IncidentService(ApiSettings(mode="demo", demo_delay=0.0, preload=False))
    yield svc
    svc.close()


@pytest.fixture(scope="module")
def client(service, tmp_path_factory):
    app = create_app(ApiSettings(mode="demo", demo_delay=0.0, preload=False), service=service, frontend_dist=None)
    with TestClient(app) as c:
        yield c


def _wait(client, run_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = client.get(f"/api/investigations/{run_id}").json()
        if view["status"] in ("completed", "failed"):
            return view
        time.sleep(0.1)
    raise AssertionError("investigation did not finish")


def test_health_and_scenarios(client):
    health = client.get("/api/health").json()
    assert health["default_mode"] == "demo" and health["metrics_backend"] == "file"
    scenarios = client.get("/api/scenarios").json()
    assert len(scenarios) == 6
    assert {s["id"] for s in scenarios} >= {"db_connection_exhaustion_001", "network_failure_001"}


def test_submit_investigate_and_read_the_report(client):
    resp = client.post("/api/incidents", json={"scenario_id": "network_failure_001", "notes": "paged at 02:52"})
    assert resp.status_code == 201
    incident = resp.json()
    assert incident["reference"] == "INC-2026-0819-01" and incident["notes"] == "paged at 02:52"
    run_id = incident["latest_investigation_id"]
    view = _wait(client, run_id)
    assert view["status"] == "completed" and view["mode"] == "demo"
    report = view["report"]
    assert report["conclusion"] == "root_cause_identified"
    assert report["probable_cause"]["service"] == "order-service"
    assert report["recommended_actions"] and all(a["requires_human_approval"] for a in report["recommended_actions"])
    assert view["evidence"] and all(e["record_ids"] for e in view["evidence"])
    assert {h["status"] for h in view["hypotheses"]} == {"supported", "refuted"}
    assert len(view["tool_calls"]) >= 5

    types = [e["type"] for e in view["events"]]
    assert types[0] == "queued" and types[-1] == "completed"
    for kind in ("step_started", "tool_call", "plan", "evidence", "hypothesis", "analysis", "report"):
        assert kind in types, kind
    assert [e["seq"] for e in view["events"]] == list(range(1, len(types) + 1))

    listed = client.get("/api/incidents").json()
    row = next(i for i in listed if i["id"] == incident["id"])
    assert row["status"] == "diagnosed" and row["conclusion"] == "root_cause_identified"


def test_event_stream_replays_and_ends(client):
    incident = client.post("/api/incidents", json={"scenario_id": "queue_backlog_001"}).json()
    run_id = incident["latest_investigation_id"]
    _wait(client, run_id)
    with client.stream("GET", f"/api/investigations/{run_id}/events") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = "".join(resp.iter_text())
    frames = [f for f in body.split("\n\n") if f.startswith("id:") or f.startswith("event: end")]
    assert frames[-1].startswith("event: end")
    events = [json.loads(f.split("data: ", 1)[1]) for f in frames[:-1]]
    assert events[0]["type"] == "queued" and events[-1]["type"] == "completed"
    # resume after a given event
    with client.stream("GET", f"/api/investigations/{run_id}/events?after={len(events) - 2}") as resp:
        tail = "".join(resp.iter_text())
    assert tail.count("id: ") == 2


def test_start_another_investigation_and_conflicts(client, service):
    incident = client.post("/api/incidents", json={"scenario_id": "resource_exhaustion_001",
                                                   "investigate": False}).json()
    assert incident["status"] == "open" and incident["latest_investigation_id"] is None
    resp = client.post(f"/api/incidents/{incident['id']}/investigations", json={})
    assert resp.status_code == 202
    _wait(client, resp.json()["id"])
    assert client.post(f"/api/incidents/{incident['id']}/investigations",
                       json={"mode": "live"}).status_code == 409  # server is demo-only
    detail = client.get(f"/api/incidents/{incident['id']}").json()
    assert len(detail["investigation_ids"]) == 1 and detail["symptoms"]


def test_metrics_signals_and_history(client):
    incident = client.post("/api/incidents", json={"scenario_id": "db_connection_exhaustion_001",
                                                   "investigate": False}).json()
    metrics = client.get(f"/api/incidents/{incident['id']}/metrics").json()
    assert metrics["service"] == "payment-service"
    assert {s["name"] for s in metrics["series"]} == {"request_rate", "error_rate", "latency_p99_ms"}
    assert all(len(s["points"]) == 90 for s in metrics["series"])
    other = client.get(f"/api/incidents/{incident['id']}/metrics",
                       params={"service": "postgres-primary", "metrics": ["cpu_utilization"]}).json()
    assert [s["name"] for s in other["series"]] == ["cpu_utilization"]
    assert client.get(f"/api/incidents/{incident['id']}/metrics", params={"service": "nope"}).status_code == 422
    signals = client.get(f"/api/incidents/{incident['id']}/signals").json()
    assert signals["events"] and "payment-service" in signals["first_anomaly_by_service"]
    history = client.get("/api/incident-history").json()
    assert len(history) == 8


def test_errors(client):
    assert client.post("/api/incidents", json={"scenario_id": "nope"}).status_code == 422
    assert client.get("/api/incidents/inc-9999").status_code == 404
    assert client.get("/api/investigations/run-9999").status_code == 404


def test_live_failure_is_reported_not_raised(monkeypatch):
    """Without credentials a live run fails cleanly with a readable message."""
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    svc = IncidentService(ApiSettings(mode="live", preload=False))
    try:
        import backend.app.agents.llm as llm_module

        class Broken:
            def __init__(self, settings):
                raise TypeError("Could not resolve authentication method.")

        monkeypatch.setattr(llm_module, "AnthropicLLM", Broken)
        incident = svc.submit("deployment_regression_001")
        run = svc.start(incident, "live", wait=True)
        assert run.status == "failed" and "ANTHROPIC_API_KEY" in run.error
        assert run.events[-1].type == "failed"
    finally:
        svc.close()


def test_preload_and_dashboard_serving(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>dashboard</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(ApiSettings(mode="demo", demo_delay=0.0, preload=True), frontend_dist=dist)
    with TestClient(app) as c:
        incidents = c.get("/api/incidents").json()
        assert len(incidents) == 1 and incidents[0]["status"] == "diagnosed"
        assert c.get("/").text == "<html>dashboard</html>"
        assert c.get("/incidents/inc-0001").text == "<html>dashboard</html>"  # client-side route
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert c.get("/api/nope").status_code == 404
