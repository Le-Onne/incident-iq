"""Scenario-specific checks for the Phase 4 incidents: each injected story is present in the data,
and each distractor really is unrelated."""

from simulator import get_scenario
from simulator.models import LogLevel, SpanStatus

from tests.simulator.helpers import before_after, series

LATENCY = "downstream_latency_001"
MEMORY = "resource_exhaustion_001"
QUEUE = "queue_backlog_001"
NETWORK = "network_failure_001"


def _self_ms(trace, span):
    children = sum(s.duration_ms for s in trace.spans if s.parent_span_id == span.span_id)
    return span.duration_ms - children


# --------------------------------------------------------------------------- #
# Downstream latency
# --------------------------------------------------------------------------- #


def test_latency_time_is_spent_in_the_provider_call(generated):
    ds, _ = generated(LATENCY)
    scenario = get_scenario(LATENCY)
    after = [t for t in ds.traces if t.start >= scenario.onset and t.root_operation == "POST /api/checkout"]
    before = [t for t in ds.traces if t.start < scenario.onset and t.root_operation == "POST /api/checkout"]
    assert after and before
    for trace in before:
        provider = next(s for s in trace.spans if s.operation == "provider.authorize")
        assert provider.duration_ms < 100
    for trace in after:
        provider = next(s for s in trace.spans if s.operation == "provider.authorize")
        assert provider.duration_ms >= 1200
        slowest = max(trace.spans, key=lambda s: _self_ms(trace, s))
        assert slowest.operation == "provider.authorize"
    failed = [t for t in after if t.status == SpanStatus.ERROR]
    assert failed and all(
        next(s for s in t.spans if s.operation == "provider.authorize").attributes["error.type"] == "ProviderTimeout"
        for t in failed)
    assert 0.08 < len(failed) / len(after) < 0.4


def test_latency_payment_internals_and_database_are_healthy(generated):
    ds, _ = generated(LATENCY)
    on = get_scenario(LATENCY).onset_minute
    for sid in ("payment-service:db_pool_in_use", "payment-service:request_rate", "payment-service:cpu_utilization"):
        pre, post = before_after(ds, sid, on)
        assert abs(post - pre) / pre < 0.15, sid
    pre, post = before_after(ds, "payment-service:latency_p99_ms", on)
    assert pre < 300 and post > 4500


def test_latency_distractors(generated):
    ds, _ = generated(LATENCY)
    scenario = get_scenario(LATENCY)
    on = scenario.onset_minute
    dep = next(d for d in ds.deployments if d.id == "deploy-auth-service-4.2.1")
    assert dep.timestamp < scenario.onset
    pre, post = before_after(ds, "auth-service:error_rate", on)
    assert post < 0.5
    cpu = series(ds, "postgres-primary:cpu_utilization")
    assert max(cpu[52:57]) > 55 and max(cpu[on:52]) < 50  # the DB spike starts after errors began
    first_timeout = min(log.timestamp for log in ds.logs if "timed out after 5000ms" in log.message)
    assert first_timeout >= scenario.onset


# --------------------------------------------------------------------------- #
# Resource exhaustion
# --------------------------------------------------------------------------- #


def test_memory_ramps_then_pods_are_oomkilled(generated):
    ds, _ = generated(MEMORY)
    scenario = get_scenario(MEMORY)
    mem = series(ds, "inventory-service:memory_utilization")
    assert max(mem[:20]) < 52
    assert mem[35] > mem[25] and mem[45] > mem[35] and max(mem[48:52]) > 93
    ooms = [log for log in ds.logs if "OOMKilled" in log.message]
    assert len(ooms) >= 8
    assert min(log.timestamp for log in ooms) == scenario.onset
    assert all(log.service == "inventory-service" and log.level == LogLevel.ERROR for log in ooms)
    pre, post = before_after(ds, "inventory-service:request_rate", scenario.onset_minute)
    assert abs(post - pre) / pre < 0.1


def test_memory_cache_logs_show_no_eviction(generated):
    ds, _ = generated(MEMORY)
    stats = [log for log in ds.logs if log.message.startswith("Stock cache stats")]
    assert len(stats) >= 5 and all("evictions=0" in log.message for log in stats)
    entries = [int(log.message.split("entries=")[1].split()[0]) for log in stats]
    assert entries == sorted(entries)


def test_memory_failures_are_connection_resets_from_inventory(generated):
    ds, _ = generated(MEMORY)
    scenario = get_scenario(MEMORY)
    failed = [t for t in ds.traces if t.status == SpanStatus.ERROR]
    assert failed
    for trace in failed:
        assert trace.start >= scenario.onset
        origin = next(s for s in trace.spans if s.attributes.get("error.type") == "ConnectionReset")
        assert origin.service == "inventory-service"


def test_memory_distractors(generated):
    ds, _ = generated(MEMORY)
    on = get_scenario(MEMORY).onset_minute
    pre, post = before_after(ds, "order-service:memory_utilization", on)
    assert abs(post - pre) < 3
    lag = [log for log in ds.logs if "replication lag" in log.message]
    assert lag and max(log.timestamp for log in lag) < get_scenario(MEMORY).at(35)


# --------------------------------------------------------------------------- #
# Queue backlog
# --------------------------------------------------------------------------- #


def test_queue_consumption_collapses_while_publishing_continues(generated):
    ds, _ = generated(QUEUE)
    on = get_scenario(QUEUE).onset_minute
    consume = series(ds, "order-queue:consume_rate")
    publish = series(ds, "order-queue:publish_rate")
    depth = series(ds, "order-queue:queue_depth")
    assert min(consume[: on - 1]) > 60 and max(consume[on:]) < 10
    assert min(publish[on:60]) > 60
    assert depth[50] > depth[45] and depth[60] > depth[50] and max(depth) == 100_000


def test_queue_poison_message_crash_loop(generated):
    ds, _ = generated(QUEUE)
    scenario = get_scenario(QUEUE)
    crashes = [log for log in ds.logs if "channel closed" in log.message]
    assert len(crashes) > 50
    assert all("msg-ord-58812" in log.message and log.service == "order-queue" for log in crashes)
    assert min(log.timestamp for log in crashes) >= scenario.onset
    origin = [log for log in ds.logs if "ord-58812 items=0" in log.message]
    assert len(origin) == 1 and origin[0].timestamp < min(log.timestamp for log in crashes)


def test_queue_checkouts_fail_only_once_queue_is_full(generated):
    ds, _ = generated(QUEUE)
    scenario = get_scenario(QUEUE)
    failed = [t for t in ds.traces if t.status == SpanStatus.ERROR]
    assert failed and all(t.start >= scenario.at(64) for t in failed)
    for trace in failed:
        publish = next(s for s in trace.spans if s.operation == "publish order.created")
        assert publish.status == SpanStatus.ERROR and publish.attributes["error.type"] == "QueueFull"
    errs = series(ds, "order-service:error_rate")
    assert max(errs[:64]) < 1.5 and min(errs[64:]) > 85


def test_queue_distractors(generated):
    ds, _ = generated(QUEUE)
    on = get_scenario(QUEUE).onset_minute
    pre, post = before_after(ds, "payment-service:error_rate", on)
    assert post < 1
    auth = series(ds, "auth-service:latency_p99_ms")
    assert max(auth[25:30]) > 120 and max(auth[on:]) < 60


# --------------------------------------------------------------------------- #
# Network failure
# --------------------------------------------------------------------------- #


def test_network_failures_only_from_zone_b_and_never_reach_payment(generated):
    ds, _ = generated(NETWORK)
    scenario = get_scenario(NETWORK)
    failed = [t for t in ds.traces if t.status == SpanStatus.ERROR]
    assert failed
    for trace in failed:
        assert trace.start >= scenario.onset
        connects = [s for s in trace.spans if s.operation == "http.connect payment-service"]
        assert len(connects) == 2 and all(s.attributes["error.type"] == "ConnectTimeout" for s in connects)
        assert all(s.attributes["cloud.availability_zone"] == "us-east-1b" for s in connects)
        assert not [s for s in trace.spans if s.service == "payment-service"]
    zone_a = [t for t in ds.traces if t.start >= scenario.onset and any(
        s.attributes.get("cloud.availability_zone") == "us-east-1a" for s in t.spans)]
    assert zone_a and all(t.status == SpanStatus.OK for t in zone_a)
    timeouts = [log for log in ds.logs if "connect timeout" in log.message]
    assert timeouts and all("zone=us-east-1b" in log.message for log in timeouts)


def test_network_payment_service_is_healthy(generated):
    ds, _ = generated(NETWORK)
    on = get_scenario(NETWORK).onset_minute
    pre, post = before_after(ds, "payment-service:error_rate", on)
    assert post < 1
    pre, post = before_after(ds, "payment-service:latency_p99_ms", on)
    assert abs(post - pre) / pre < 0.15
    pre, post = before_after(ds, "payment-service:request_rate", on)
    assert post < pre * 0.85
    assert not [log for log in ds.logs if log.service == "payment-service" and log.level == LogLevel.ERROR]


def test_network_payment_deploy_precedes_onset(generated):
    ds, _ = generated(NETWORK)
    scenario = get_scenario(NETWORK)
    dep = next(d for d in ds.deployments if d.id == "deploy-payment-service-5.3.0")
    assert scenario.at(30) < dep.timestamp < scenario.onset
    errs = series(ds, "order-service:error_rate")
    assert max(errs[34:scenario.onset_minute]) < 1.5
