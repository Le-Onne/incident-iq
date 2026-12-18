"""search_logs on both scenarios: it surfaces the real evidence and the distractors."""

from datetime import timedelta

import pytest

from simulator import get_scenario
from simulator.models import LogLevel

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def test_finds_every_pool_timeout(tools_for, generated):
    _, truth = generated(DB)
    out = tools_for(DB)["search_logs"](query="timeout acquiring connection", limit=500)
    expected = set(truth.signal("pool_timeout_logs").record_ids)
    assert out.total_matches == len(expected)
    assert {log.id for log in out.logs} == expected
    assert out.counts_by_service == {"payment-service": len(expected)}
    assert out.first_seen >= get_scenario(DB).onset
    assert out.patterns[0].count == len(expected) and "payments-pool" in out.patterns[0].pattern


def test_errors_only_come_from_payment_service(tools_for):
    out = tools_for(DB)["search_logs"](min_level="ERROR")
    assert set(out.counts_by_service) == {"payment-service"}
    assert set(out.counts_by_level) == {"ERROR"}
    assert out.truncated and out.returned == 50


def test_batch_job_start_is_findable_and_precedes_onset(tools_for, generated):
    _, truth = generated(DB)
    out = tools_for(DB)["search_logs"](service="payment-service", query="settlement-reconciliation started")
    assert out.total_matches == 1
    assert out.logs[0].timestamp < get_scenario(DB).onset
    assert out.logs[0].id in truth.signal("batch_job_running").record_ids


def test_auth_cache_warning_distractor_spans_the_whole_window(tools_for):
    out = tools_for(DB)["search_logs"](service="auth-service", min_level="WARN")
    onset = get_scenario(DB).onset
    assert out.total_matches > 5
    assert out.first_seen < onset - timedelta(minutes=30) and out.last_seen > onset + timedelta(minutes=30)


def test_trace_id_filter_links_logs_to_a_failing_trace(tools_for):
    tools = tools_for(DB)
    failing = tools["get_traces"](status="ERROR", limit=1).traces[0]
    out = tools["search_logs"](trace_id=failing.trace_id)
    assert out.total_matches >= 1
    assert all(log.trace_id == failing.trace_id for log in out.logs)
    assert any("Timeout acquiring connection" in log.message for log in out.logs)


def test_time_range_order_and_limit(tools_for):
    s = get_scenario(DB)
    start, end = s.at(60), s.at(65)
    tools = tools_for(DB)
    asc = tools["search_logs"](start=start, end=end, limit=500)
    desc = tools["search_logs"](start=start, end=end, limit=5, order="desc")
    assert asc.total_matches == desc.total_matches > 5
    assert all(start <= log.timestamp <= end for log in asc.logs)
    assert [log.id for log in desc.logs] == [log.id for log in reversed(asc.logs)][:5]
    assert desc.truncated and desc.returned == 5


def test_regression_errors_point_at_inventory_v240(tools_for, generated):
    _, truth = generated(DEPLOY)
    out = tools_for(DEPLOY)["search_logs"](service="inventory-service", min_level="ERROR", limit=500)
    assert out.total_matches == len(truth.signal("inventory_exception_logs").record_ids)
    assert {log.version for log in out.logs} == {"2.4.0"}
    assert all("TypeError" in log.message and "sku=BNDL-" in log.message for log in out.logs)
    assert out.first_seen >= get_scenario(DEPLOY).onset


def test_regression_order_errors_cite_inventory(tools_for):
    out = tools_for(DEPLOY)["search_logs"](service="order-service", min_level="ERROR", limit=500)
    assert out.total_matches > 100
    assert all("inventory-service" in log.message for log in out.logs)


def test_regression_autovacuum_distractor_ends_before_onset(tools_for):
    out = tools_for(DEPLOY)["search_logs"](service="postgres-primary", query="vacuum")
    assert out.total_matches == 2
    assert out.last_seen < get_scenario(DEPLOY).onset


@pytest.mark.parametrize("sid", [DB, DEPLOY])
def test_min_level_is_inclusive(tools_for, sid):
    tools = tools_for(sid)
    everything = tools["search_logs"](limit=1).counts_by_level
    warn_up = tools["search_logs"](min_level="WARN", limit=1)
    assert set(warn_up.counts_by_level) <= {LogLevel.WARN.value, LogLevel.ERROR.value}
    assert warn_up.total_matches == everything.get("WARN", 0) + everything.get("ERROR", 0) > 0
