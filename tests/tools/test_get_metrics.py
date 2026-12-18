"""get_metrics on both scenarios: stats, before/after split and change detection."""

from datetime import timedelta

from simulator import get_scenario

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def _one(out, name):
    return next(s for s in out.series if s.name == name)


def test_payment_pool_saturates_at_onset(tools_for):
    s = get_scenario(DB)
    out = tools_for(DB)["get_metrics"](service="payment-service", metrics=["db_pool_in_use", "db_pool_wait_ms"],
                                       split_at=s.onset)
    pool = _one(out, "db_pool_in_use")
    assert pool.id == "payment-service:db_pool_in_use"
    assert pool.split.after_mean == 20 and pool.split.before_mean < 15
    assert s.at(45) <= pool.largest_shift.at <= s.at(52)
    wait = _one(out, "db_pool_wait_ms")
    assert wait.split.after_mean > 3000 and wait.largest_shift.shift_sigma > 3


def test_payment_traffic_is_flat(tools_for):
    out = tools_for(DB)["get_metrics"](service="payment-service", metrics=["request_rate"],
                                       split_at=get_scenario(DB).onset)
    rate = out.series[0]
    assert abs(rate.split.change_pct) < 10
    assert abs(rate.largest_shift.shift_sigma) < 3


def test_database_server_and_other_pools_are_healthy(tools_for):
    tools = tools_for(DB)
    onset = get_scenario(DB).onset
    pg = tools["get_metrics"](service="postgres-primary", metrics=["active_connections", "max_connections"])
    assert _one(pg, "active_connections").stats.max < 0.5 * _one(pg, "max_connections").stats.max
    for svc in ("order-service", "inventory-service"):
        pool = tools["get_metrics"](service=svc, metrics=["db_pool_in_use"], split_at=onset).series[0]
        assert pool.split.after_mean < pool.split.before_mean * 1.3


def test_lists_all_metrics_and_points_on_request(tools_for):
    s = get_scenario(DB)
    tools = tools_for(DB)
    everything = tools["get_metrics"](service="payment-service")
    assert {m.name for m in everything.series} == set(everything.available_metrics)
    assert {"error_rate", "db_pool_in_use", "db_pool_wait_ms"} <= set(everything.available_metrics)
    assert all(m.points is None for m in everything.series)

    window = tools["get_metrics"](service="payment-service", metrics=["error_rate"], include_points=True,
                                  start=s.at(40), end=s.at(59))
    series = window.series[0]
    assert series.stats.count == len(series.points) == 20
    assert series.points[0].timestamp == s.at(40)


def test_unknown_metric_is_reported_with_alternatives(tools_for):
    result = tools_for(DB)["get_metrics"].invoke({"service": "payment-service", "metrics": ["queue_depth"]})
    assert not result.ok
    assert "queue_depth" in result.error and "db_pool_in_use" in result.error


def test_inventory_error_rate_steps_exactly_at_deploy(tools_for):
    s = get_scenario(DEPLOY)
    out = tools_for(DEPLOY)["get_metrics"](service="inventory-service", metrics=["error_rate"])
    shift = out.series[0].largest_shift
    assert shift.at == s.onset
    assert shift.after_mean > 5 and shift.before_mean < 1 and shift.shift_sigma > 3


def test_payment_deploy_distractor_leaves_payment_errors_flat(tools_for):
    s = get_scenario(DEPLOY)
    out = tools_for(DEPLOY)["get_metrics"](service="payment-service", metrics=["error_rate"], split_at=s.at(25))
    assert out.series[0].split.after_mean < 1


def test_autovacuum_spike_is_over_before_onset(tools_for):
    s = get_scenario(DEPLOY)
    tools = tools_for(DEPLOY)
    during = tools["get_metrics"](service="postgres-primary", metrics=["cpu_utilization"],
                                  start=s.at(38), end=s.at(44)).series[0]
    after = tools["get_metrics"](service="postgres-primary", metrics=["cpu_utilization"],
                                 start=s.onset + timedelta(minutes=1)).series[0]
    assert during.stats.mean > 60
    assert after.stats.max < 50
