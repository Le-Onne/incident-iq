"""get_service_dependencies on both scenarios, read from the relational store."""

import pytest

from simulator.models import EvidenceSource

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


@pytest.mark.parametrize("sid", [DB, DEPLOY])
def test_labelled_dependency_evidence_is_returned(tools_for, generated, sid):
    _, truth = generated(sid)
    tool = tools_for(sid)["get_service_dependencies"]
    for signal in truth.signals:
        if signal.source != EvidenceSource.DEPENDENCIES:
            continue
        edge_ids = {e.id for e in tool(service=signal.service).edges}
        assert set(signal.record_ids) <= edge_ids


def test_payment_service_neighbours(tools_for):
    out = tools_for(DB)["get_service_dependencies"](service="payment-service")
    assert out.service.team == "payments"
    assert out.downstream == ["postgres-primary"]
    assert out.upstream == ["order-service"]
    assert {c.name for c in out.components} == {"payment-service", "postgres-primary", "order-service"}


def test_multi_hop_upstream_reaches_the_gateway(tools_for):
    out = tools_for(DEPLOY)["get_service_dependencies"](service="inventory-service", direction="upstream", depth=3)
    assert set(out.upstream) == {"order-service", "api-gateway"}
    assert out.downstream == []
    assert all(e.direction == "upstream" for e in out.edges)
    assert {e.depth for e in out.edges} == {1, 2}


def test_gateway_reaches_everything_downstream(tools_for):
    out = tools_for(DB)["get_service_dependencies"](service="api-gateway", direction="downstream", depth=5)
    assert set(out.downstream) == {"auth-service", "order-service", "inventory-service", "payment-service",
                                   "postgres-primary", "order-queue"}
    queue = next(e for e in out.edges if e.target == "order-queue")
    assert (queue.protocol, queue.critical) == ("amqp", False)


def test_depth_is_bounded(tools_for):
    tool = tools_for(DB)["get_service_dependencies"]
    assert not tool.invoke({"service": "payment-service", "depth": 0}).ok
    assert not tool.invoke({"service": "payment-service", "depth": 6}).ok
