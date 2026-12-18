"""Scenario-specific checks: the injected story is actually present in the data."""

from simulator import get_scenario
from simulator.models import LogLevel, SpanStatus

from tests.simulator.helpers import before_after, series

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


# --------------------------------------------------------------------------- #
# Database connection exhaustion
# --------------------------------------------------------------------------- #


def test_db_pool_saturates_only_for_payments(generated):
    ds, _ = generated(DB)
    onset = get_scenario(DB).onset_minute
    pool = series(ds, "payment-service:db_pool_in_use")
    assert max(pool[: onset - 5]) < 15
    assert all(v == 20 for v in pool[onset:])
    for other in ("order-service:db_pool_in_use", "inventory-service:db_pool_in_use"):
        pre, post = before_after(ds, other, onset)
        assert post < pre * 1.3


def test_db_error_rate_jumps_without_traffic_spike(generated):
    ds, _ = generated(DB)
    onset = get_scenario(DB).onset_minute
    pre, post = before_after(ds, "payment-service:error_rate", onset)
    assert pre < 1 and 30 < post < 46
    pre_rps, post_rps = before_after(ds, "payment-service:request_rate", onset)
    assert abs(post_rps - pre_rps) / pre_rps < 0.1


def test_db_server_itself_has_headroom(generated):
    ds, _ = generated(DB)
    active = series(ds, "postgres-primary:active_connections")
    assert max(active) < 0.5 * series(ds, "postgres-primary:max_connections")[0]
    assert max(series(ds, "postgres-primary:cpu_utilization")) < 60


def test_db_pool_timeouts_start_at_onset_and_job_starts_before(generated):
    ds, truth = generated(DB)
    scenario = get_scenario(DB)
    timeouts = [log for log in ds.logs if "Timeout acquiring connection" in log.message]
    assert len(timeouts) > 100
    assert all(log.service == "payment-service" and log.level == LogLevel.ERROR for log in timeouts)
    assert min(log.timestamp for log in timeouts) >= scenario.onset
    job = [log for log in ds.logs if "settlement-reconciliation started" in log.message]
    assert len(job) == 1 and job[0].timestamp < scenario.onset
    assert set(truth.signal("pool_timeout_logs").record_ids) == {log.id for log in timeouts}


def test_db_failing_traces_time_out_acquiring_connection(generated):
    ds, _ = generated(DB)
    scenario = get_scenario(DB)
    failed = [t for t in ds.traces if t.status == SpanStatus.ERROR]
    assert failed and all(t.start >= scenario.onset for t in failed)
    for trace in failed:
        acquire = next(s for s in trace.spans if s.operation == "db.acquire_connection" and s.service == "payment-service")
        assert acquire.status == SpanStatus.ERROR and acquire.duration_ms >= 5000
    healthy_before = [t for t in ds.traces if t.start < scenario.at(45) and t.root_operation.startswith("POST")]
    for trace in healthy_before:
        acquire = next(s for s in trace.spans if s.operation == "db.acquire_connection" and s.service == "payment-service")
        assert acquire.duration_ms < 50


def test_db_distractor_deploy_precedes_onset_but_is_unrelated(generated):
    ds, _ = generated(DB)
    scenario = get_scenario(DB)
    dep = next(d for d in ds.deployments if d.id == "deploy-order-service-3.9.0")
    assert scenario.at(30) < dep.timestamp < scenario.onset
    # order-service is healthy between its deploy and the onset
    errs = series(ds, "order-service:error_rate")[41:scenario.onset_minute]
    assert max(errs) < 1.5


# --------------------------------------------------------------------------- #
# Deployment regression
# --------------------------------------------------------------------------- #


def test_regression_errors_start_with_the_deploy(generated):
    ds, _ = generated(DEPLOY)
    scenario = get_scenario(DEPLOY)
    dep = next(d for d in ds.deployments if d.id == "deploy-inventory-service-2.4.0")
    assert dep.timestamp == scenario.onset and dep.previous_version == "2.3.7"
    pre, post = before_after(ds, "inventory-service:error_rate", scenario.onset_minute, settle=0)
    assert pre < 0.5 and post > 5
    assert max(series(ds, "inventory-service:error_rate")[: scenario.onset_minute]) < 1


def test_regression_exceptions_only_on_new_version_and_bundle_skus(generated):
    ds, _ = generated(DEPLOY)
    exc = [log for log in ds.logs if log.service == "inventory-service" and log.level == LogLevel.ERROR]
    assert len(exc) > 100
    assert all(log.version == "2.4.0" for log in exc)
    assert all(log.attributes["sku"].startswith("BNDL-") for log in exc)
    assert all("TypeError" in log.message for log in exc)


def test_regression_failing_traces_end_at_reserve_stock(generated):
    ds, _ = generated(DEPLOY)
    scenario = get_scenario(DEPLOY)
    failed = [t for t in ds.traces if t.status == SpanStatus.ERROR]
    assert failed
    for trace in failed:
        assert trace.start >= scenario.onset
        reserve = next(s for s in trace.spans if s.operation == "ReserveStock")
        assert reserve.status == SpanStatus.ERROR
        assert reserve.attributes["service.version"] == "2.4.0"
        assert reserve.attributes["sku"].startswith("BNDL-")
        assert not [s for s in trace.spans if s.parent_span_id == reserve.span_id], "no DB call after crash"
        assert not [s for s in trace.spans if s.service == "payment-service"], "payment never reached"
    # bundle lookups (browse) keep working on the new version
    browse_bundle = [t for t in ds.traces if t.start >= scenario.onset and t.root_operation.startswith("GET")
                     and any(s.attributes.get("sku", "").startswith("BNDL-") for s in t.spans)]
    assert browse_bundle and all(t.status == SpanStatus.OK for t in browse_bundle)


def test_regression_distractors_resolve_before_onset(generated):
    ds, _ = generated(DEPLOY)
    scenario = get_scenario(DEPLOY)
    onset = scenario.onset_minute
    cpu = series(ds, "postgres-primary:cpu_utilization")
    assert max(cpu[38:45]) > 55 and max(cpu[onset:]) < 50
    depth = series(ds, "order-queue:queue_depth")
    assert max(depth[30:33]) > 300 and max(depth[onset - 5:]) < 100
    pre, post = before_after(ds, "payment-service:error_rate", onset)
    assert post < 1
    vacuum = [log for log in ds.logs if "automatic vacuum" in log.message]
    assert vacuum and max(log.timestamp for log in vacuum) < scenario.onset
