"""Trace plans: a mutable span tree that scenarios can tweak before rendering.

The generator builds a healthy plan for each sampled request, hands it to the
scenario (which may slow spans down, mark them failed, drop downstream calls or
attach log lines), then renders it into concrete :class:`~simulator.models.Trace`
objects with timestamps and ids.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from simulator.models import LogLevel, Span, SpanStatus, Trace
from simulator.services.catalog import (
    API_GATEWAY,
    AUTH,
    DATABASE,
    INVENTORY,
    ORDER,
    PAYMENT,
    QUEUE,
)

CHECKOUT = "checkout"
BROWSE = "browse"


@dataclass
class PlannedLog:
    """A log line to be emitted. ``minute`` is a float offset into the window."""

    service: str
    level: LogLevel
    message: str
    minute: float = 0.0
    attributes: dict[str, Any] = field(default_factory=dict)
    signal_key: str | None = None
    trace_id: str | None = None


@dataclass
class SpanPlan:
    service: str
    operation: str
    self_ms: float
    children: list[SpanPlan] = field(default_factory=list)
    status: SpanStatus = SpanStatus.OK
    attributes: dict[str, Any] = field(default_factory=dict)
    logs: list[PlannedLog] = field(default_factory=list)

    def walk(self) -> Iterator[SpanPlan]:
        yield self
        for c in self.children:
            yield from c.walk()

    def find(self, service: str, operation: str) -> SpanPlan | None:
        for s in self.walk():
            if s.service == service and s.operation == operation:
                return s
        return None

    def path_to(self, target: SpanPlan) -> list[SpanPlan] | None:
        if self is target:
            return [self]
        for c in self.children:
            p = c.path_to(target)
            if p is not None:
                return [self, *p]
        return None


def fail(root: SpanPlan, target: SpanPlan, http_status: int = 500, stop_siblings: bool = True) -> None:
    """Mark ``target`` and all its ancestors as failed.

    With ``stop_siblings`` the calls an ancestor would have made *after* the
    failing child are dropped, mimicking an early return on error.
    """
    path = root.path_to(target)
    if path is None:
        raise ValueError("target span is not part of this plan")
    for i, span in enumerate(path):
        span.status = SpanStatus.ERROR
        if "http.status_code" in span.attributes:
            span.attributes["http.status_code"] = http_status if span is target else 500
        if stop_siblings and i + 1 < len(path):
            child = path[i + 1]
            idx = span.children.index(child)
            span.children = span.children[: idx + 1]


def _http(method_path: str, status: int = 200) -> dict[str, Any]:
    method, _, route = method_path.partition(" ")
    return {"http.method": method, "http.route": route, "http.status_code": status}


def _j(rng: random.Random, ms: float, spread: float = 0.25) -> float:
    return max(0.2, rng.gauss(ms, ms * spread))


def checkout_plan(rng: random.Random) -> SpanPlan:
    sku = rng.choice(["SKU-1042", "SKU-2210", "SKU-3307", "SKU-4120", "BNDL-7001", "BNDL-7002"])
    return SpanPlan(API_GATEWAY, "POST /api/checkout", _j(rng, 8), attributes=_http("POST /api/checkout"), children=[
        SpanPlan(AUTH, "ValidateToken", _j(rng, 5), attributes=_http("POST /v1/validate")),
        SpanPlan(ORDER, "CreateOrder", _j(rng, 15), attributes=_http("POST /v1/orders"), children=[
            SpanPlan(INVENTORY, "ReserveStock", _j(rng, 6), attributes={**_http("POST /v1/reservations"), "sku": sku},
                     children=[
                         SpanPlan(INVENTORY, "db.acquire_connection", _j(rng, 1.2), attributes={"db.pool": "inventory-pool"}),
                         SpanPlan(DATABASE, "UPDATE inventory.stock_levels", _j(rng, 4), attributes={"db.system": "postgresql"}),
                     ]),
            SpanPlan(PAYMENT, "ChargePayment", _j(rng, 45), attributes=_http("POST /v1/charges"), children=[
                SpanPlan(PAYMENT, "db.acquire_connection", _j(rng, 1.5), attributes={"db.pool": "payments-pool"}),
                SpanPlan(DATABASE, "INSERT payments.charges", _j(rng, 3), attributes={"db.system": "postgresql"}),
            ]),
            SpanPlan(ORDER, "db.acquire_connection", _j(rng, 1.2), attributes={"db.pool": "orders-pool"}),
            SpanPlan(DATABASE, "INSERT orders.orders", _j(rng, 3), attributes={"db.system": "postgresql"}),
            SpanPlan(QUEUE, "publish order.created", _j(rng, 2), attributes={"messaging.system": "amqp"}),
        ]),
    ])


def browse_plan(rng: random.Random) -> SpanPlan:
    sku = rng.choice(["SKU-1042", "SKU-2210", "SKU-3307", "BNDL-7001"])
    return SpanPlan(API_GATEWAY, "GET /api/products/{sku}", _j(rng, 5), attributes=_http("GET /api/products/{sku}"),
                    children=[
                        SpanPlan(AUTH, "ValidateToken", _j(rng, 5), attributes=_http("POST /v1/validate")),
                        SpanPlan(INVENTORY, "GetStock", _j(rng, 4), attributes={**_http("GET /v1/stock/{sku}"), "sku": sku},
                                 children=[
                                     SpanPlan(INVENTORY, "db.acquire_connection", _j(rng, 1.0),
                                              attributes={"db.pool": "inventory-pool"}),
                                     SpanPlan(DATABASE, "SELECT inventory.stock_levels", _j(rng, 2),
                                              attributes={"db.system": "postgresql"}),
                                 ]),
                    ])


PLAN_BUILDERS: dict[str, Callable[[random.Random], SpanPlan]] = {CHECKOUT: checkout_plan, BROWSE: browse_plan}


def _hex(rng: random.Random, nbytes: int) -> str:
    return f"{rng.getrandbits(nbytes * 8):0{nbytes * 2}x}"


def render(
    plan: SpanPlan,
    start: datetime,
    rng: random.Random,
    version_at: Callable[[str, datetime], str],
    window_start: datetime,
) -> tuple[Trace, list[PlannedLog]]:
    """Turn a plan into a Trace. Returns the trace and any logs attached to spans."""
    trace_id = _hex(rng, 16)
    spans: list[Span] = []
    logs: list[PlannedLog] = []

    def visit(p: SpanPlan, t0: datetime, parent_id: str | None) -> float:
        span_id = _hex(rng, 8)
        pre = p.self_ms / 2
        cursor = t0 + timedelta(milliseconds=pre)
        child_total = 0.0
        index = len(spans)
        spans.append(None)  # type: ignore[arg-type]  # placeholder, keeps parent-first order
        for c in p.children:
            d = visit(c, cursor, span_id)
            cursor += timedelta(milliseconds=d)
            child_total += d
        duration = round(p.self_ms + child_total, 2)
        attrs = {**p.attributes, "service.version": version_at(p.service, t0)}
        spans[index] = Span(span_id=span_id, parent_span_id=parent_id, service=p.service, operation=p.operation,
                            start=t0, duration_ms=duration, status=p.status, attributes=attrs)
        end = t0 + timedelta(milliseconds=duration)
        for log in p.logs:
            log.trace_id = trace_id
            log.minute = (end - window_start).total_seconds() / 60.0
            logs.append(log)
        return duration

    total = visit(plan, start, None)
    trace = Trace(trace_id=trace_id, root_operation=plan.operation, start=start, duration_ms=round(total, 2),
                  status=plan.status, spans=spans)
    return trace, logs
