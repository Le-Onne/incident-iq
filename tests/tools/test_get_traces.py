"""get_traces on both scenarios: where requests spend time and where errors start."""

import pytest

from simulator import get_scenario
from simulator.models import SpanStatus

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def test_failing_checkouts_originate_in_payment_pool_acquire(tools_for):
    out = tools_for(DB)["get_traces"](status="ERROR", limit=100)
    assert out.total_matches == out.error_count > 10
    assert out.error_origins == {"payment-service db.acquire_connection": out.error_count}
    onset = get_scenario(DB).onset
    for t in out.traces:
        assert t.start >= onset
        assert t.error_origin.error_type == "PoolTimeoutError"
        assert t.slowest_span.operation == "db.acquire_connection" and t.slowest_span.self_ms >= 5000


def test_breakdown_ranks_pool_wait_first_after_job_start(tools_for):
    s = get_scenario(DB)
    tools = tools_for(DB)
    after = tools["get_traces"](operation="checkout", start=s.at(48), include_spans=False)
    top = after.span_breakdown[0]
    assert (top.service, top.operation) == ("payment-service", "db.acquire_connection")
    assert top.mean_self_ms > 500

    before = tools["get_traces"](operation="checkout", end=s.at(47), include_spans=False)
    acquire = next(b for b in before.span_breakdown
                   if (b.service, b.operation) == ("payment-service", "db.acquire_connection"))
    assert acquire.mean_ms < 10 and acquire.error_count == 0


def test_checkout_traces_since_job_start_match_labelled_evidence(tools_for, generated):
    _, truth = generated(DB)
    s = get_scenario(DB)
    out = tools_for(DB)["get_traces"](operation="POST /api/checkout", start=s.at(48), limit=100,
                                      include_spans=False)
    assert {t.trace_id for t in out.traces} == set(truth.signal("trace_pool_wait").record_ids)


def test_lookup_by_id_and_sort_by_duration(tools_for):
    tools = tools_for(DB)
    slowest = tools["get_traces"](sort="duration", limit=5, include_spans=False)
    durations = [t.duration_ms for t in slowest.traces]
    assert durations == sorted(durations, reverse=True) and slowest.truncated

    one = tools["get_traces"](trace_id=slowest.traces[0].trace_id)
    assert one.total_matches == 1
    assert one.traces[0].spans and len(one.traces[0].spans) == one.traces[0].span_count
    assert not tools["get_traces"].invoke({"trace_id": "does-not-exist"}).ok


def test_regression_failures_originate_in_inventory_reserve(tools_for, generated):
    _, truth = generated(DEPLOY)
    out = tools_for(DEPLOY)["get_traces"](status="ERROR", limit=100)
    assert {t.trace_id for t in out.traces} == set(truth.signal("trace_reserve_failure").record_ids)
    assert out.error_origins == {"inventory-service ReserveStock": out.error_count}
    for t in out.traces:
        origin = next(sp for sp in t.spans if sp.span_id == t.error_origin.span_id)
        assert origin.attributes["service.version"] == "2.4.0"
        assert origin.attributes["sku"].startswith("BNDL-")
        assert t.error_origin.error_type == "TypeError"
        # Crashes before it reaches the database.
        assert not any(sp.parent_span_id == origin.span_id for sp in t.spans)


def test_regression_bundle_lookups_still_succeed(tools_for):
    out = tools_for(DEPLOY)["get_traces"](operation="GetStock", start=get_scenario(DEPLOY).onset, limit=100)
    assert out.total_matches > 0 and out.error_count == 0


@pytest.mark.parametrize("sid", [DB, DEPLOY])
def test_service_and_duration_filters(tools_for, sid):
    out = tools_for(sid)["get_traces"](service="auth-service", min_duration_ms=100, limit=100)
    assert all("auth-service" in t.services and t.duration_ms >= 100 for t in out.traces)
    assert all(t.status in (SpanStatus.OK, SpanStatus.ERROR) for t in out.traces)
