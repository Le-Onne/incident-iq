"""correlate_signals: the cross-service timeline puts the root cause before its symptoms and shows
distractors at the wrong time."""

import pytest

from simulator import get_scenario


def _events(out, kind=None, service=None):
    return [e for e in out.events if (kind is None or e.kind == kind) and (service is None or e.service == service)]


def test_timeline_is_sorted_and_cites_real_records(tools_for, generated):
    sid = "db_connection_exhaustion_001"
    ds, _ = generated(sid)
    out = tools_for(sid)["correlate_signals"]()
    stamps = [e.at for e in out.events]
    assert stamps == sorted(stamps)
    known = ({m.id for m in ds.metrics} | {log.id for log in ds.logs} | {t.trace_id for t in ds.traces}
             | {d.id for d in ds.deployments})
    assert all(e.id in known for e in out.events)


def test_pool_saturation_precedes_payment_errors(tools_for):
    sid = "db_connection_exhaustion_001"
    s = get_scenario(sid)
    out = tools_for(sid)["correlate_signals"]()
    pool = next(e for e in _events(out, "metric_shift", "payment-service") if e.id.endswith("db_pool_in_use"))
    errors = next(e for e in _events(out, "metric_shift", "payment-service") if e.id.endswith("error_rate"))
    assert pool.at == s.at(48) and pool.at < errors.at == s.onset
    [origin] = _events(out, "trace_errors")
    assert origin.service == "payment-service" and "db.acquire_connection" in origin.summary
    deploy = next(e for e in _events(out, "deployment"))
    assert deploy.id == "deploy-order-service-3.9.0" and deploy.at < pool.at


def test_recovered_distractor_is_marked(tools_for):
    sid = "deployment_regression_001"
    s = get_scenario(sid)
    out = tools_for(sid)["correlate_signals"](services=["postgres-primary"], kinds=["metric_shift"])
    cpu = next(e for e in out.events if e.id == "postgres-primary:cpu_utilization")
    assert cpu.at == s.at(38) and cpu.recovered_at is not None and cpu.recovered_at <= s.onset
    assert "back to normal" in cpu.summary


def test_network_failure_points_at_order_service_not_payment(tools_for):
    sid = "network_failure_001"
    s = get_scenario(sid)
    out = tools_for(sid)["correlate_signals"]()
    origins = _events(out, "trace_errors")
    assert [o.service for o in origins] == ["order-service"]
    payment_shifts = _events(out, "metric_shift", "payment-service")
    assert [e.id for e in payment_shifts] == ["payment-service:request_rate"]  # traffic drops, errors do not
    assert all(e.at >= s.onset for e in payment_shifts)


@pytest.mark.parametrize("sid,service,metric", [
    ("downstream_latency_001", "payment-service", "latency_p99_ms"),
    ("resource_exhaustion_001", "inventory-service", "memory_utilization"),
    ("queue_backlog_001", "order-queue", "consume_rate"),
])
def test_root_cause_metric_moves_first(tools_for, sid, service, metric):
    out = tools_for(sid)["correlate_signals"](kinds=["metric_shift"])
    root = next(e for e in out.events if e.id == f"{service}:{metric}")
    symptoms = [e for e in out.events if e.service in ("api-gateway", "order-service") and "error_rate" in e.id]
    assert symptoms and all(root.at <= e.at for e in symptoms)
    assert out.first_anomaly_by_service[service] <= min(e.at for e in symptoms)


def test_filters_and_time_range(tools_for):
    sid = "queue_backlog_001"
    s = get_scenario(sid)
    out = tools_for(sid)["correlate_signals"](start=s.at(30), end=s.at(60), services=["order-queue"],
                                             kinds=["log_pattern"], log_patterns_per_service=1)
    assert len(out.events) == 1
    [e] = out.events
    assert e.service == "order-queue" and s.at(30) <= e.at <= s.at(60) and e.count > 10


def test_unknown_service_is_an_error(tools_for):
    result = tools_for("queue_backlog_001")["correlate_signals"].invoke({"services": ["nope"]})
    assert not result.ok and "unknown service" in result.error
