"""Static description of the simulated e-commerce platform.

Seven components: five HTTP services, one PostgreSQL database and one message
queue. Each component has a baseline version, a metric profile (normal-state
mean and noise) and a set of background log lines emitted during healthy
operation.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from simulator.models import Component, ComponentKind, Dependency, LogLevel, Topology

API_GATEWAY = "api-gateway"
AUTH = "auth-service"
ORDER = "order-service"
PAYMENT = "payment-service"
INVENTORY = "inventory-service"
DATABASE = "postgres-primary"
QUEUE = "order-queue"

HTTP_SERVICES = [API_GATEWAY, AUTH, ORDER, PAYMENT, INVENTORY]
DB_POOL_SERVICES = [ORDER, PAYMENT, INVENTORY]
ALL_COMPONENTS = [*HTTP_SERVICES, DATABASE, QUEUE]

# Name of the connection pool each DB-using service owns.
DB_POOL_NAMES = {
    ORDER: "orders-pool",
    PAYMENT: "payments-pool",
    INVENTORY: "inventory-pool",
}
DB_POOL_SIZE = {ORDER: 30, PAYMENT: 20, INVENTORY: 25}
POSTGRES_MAX_CONNECTIONS = 200


def build_topology() -> Topology:
    components = [
        Component(name=API_GATEWAY, kind=ComponentKind.SERVICE, team="platform",
                  description="Public entry point; routes and authenticates requests."),
        Component(name=AUTH, kind=ComponentKind.SERVICE, team="identity",
                  description="Validates session tokens (JWT) for every request."),
        Component(name=ORDER, kind=ComponentKind.SERVICE, team="checkout",
                  description="Creates orders and orchestrates the checkout flow."),
        Component(name=PAYMENT, kind=ComponentKind.SERVICE, team="payments",
                  description="Charges customers and runs settlement batch jobs."),
        Component(name=INVENTORY, kind=ComponentKind.SERVICE, team="catalog",
                  description="Stock levels and stock reservations."),
        Component(name=DATABASE, kind=ComponentKind.DATABASE, team="data-platform",
                  description="Shared PostgreSQL 16 primary (orders, payments, inventory schemas)."),
        Component(name=QUEUE, kind=ComponentKind.QUEUE, team="platform",
                  description="Message queue carrying order-created events for fulfilment."),
    ]
    deps = [
        Dependency(source=API_GATEWAY, target=AUTH, protocol="http"),
        Dependency(source=API_GATEWAY, target=ORDER, protocol="http"),
        Dependency(source=API_GATEWAY, target=INVENTORY, protocol="http"),
        Dependency(source=ORDER, target=INVENTORY, protocol="http"),
        Dependency(source=ORDER, target=PAYMENT, protocol="http"),
        Dependency(source=ORDER, target=DATABASE, protocol="postgres"),
        Dependency(source=ORDER, target=QUEUE, protocol="amqp", critical=False),
        Dependency(source=PAYMENT, target=DATABASE, protocol="postgres"),
        Dependency(source=INVENTORY, target=DATABASE, protocol="postgres"),
    ]
    return Topology(components=components, dependencies=deps)


BASELINE_VERSIONS = {
    API_GATEWAY: "1.14.2",
    AUTH: "4.2.0",
    ORDER: "3.8.0",
    PAYMENT: "5.2.0",
    INVENTORY: "2.3.7",
    DATABASE: "16.4",
    QUEUE: "3.13.1",
}


@dataclass(frozen=True)
class MetricProfile:
    name: str
    unit: str
    mean: float
    noise: float  # standard deviation as a fraction of mean
    lo: float = 0.0
    hi: float | None = None


def _http_metrics(rps: float, p50: float, p99: float, err: float, cpu: float, mem: float):
    return [
        MetricProfile("request_rate", "req/s", rps, 0.06),
        MetricProfile("error_rate", "percent", err, 0.30, hi=100.0),
        MetricProfile("latency_p50_ms", "ms", p50, 0.08),
        MetricProfile("latency_p99_ms", "ms", p99, 0.10),
        MetricProfile("cpu_utilization", "percent", cpu, 0.07, hi=100.0),
        MetricProfile("memory_utilization", "percent", mem, 0.02, hi=100.0),
    ]


def _pool_metrics(service: str, in_use: float):
    return [
        MetricProfile("db_pool_in_use", "connections", in_use, 0.20, hi=DB_POOL_SIZE[service]),
        MetricProfile("db_pool_size", "connections", DB_POOL_SIZE[service], 0.0),
        MetricProfile("db_pool_wait_ms", "ms", 1.5, 0.40),
    ]


METRIC_PROFILES: dict[str, list[MetricProfile]] = {
    API_GATEWAY: _http_metrics(420, 45, 320, 0.25, 38, 52),
    AUTH: _http_metrics(430, 6, 25, 0.05, 30, 41),
    ORDER: [*_http_metrics(85, 70, 260, 0.20, 44, 58), *_pool_metrics(ORDER, 9)],
    PAYMENT: [*_http_metrics(80, 55, 180, 0.30, 36, 49), *_pool_metrics(PAYMENT, 6)],
    INVENTORY: [*_http_metrics(310, 12, 60, 0.15, 33, 46), *_pool_metrics(INVENTORY, 8)],
    DATABASE: [
        MetricProfile("active_connections", "connections", 58, 0.08, hi=POSTGRES_MAX_CONNECTIONS),
        MetricProfile("max_connections", "connections", POSTGRES_MAX_CONNECTIONS, 0.0),
        MetricProfile("cpu_utilization", "percent", 35, 0.07, hi=100.0),
        MetricProfile("query_latency_p99_ms", "ms", 24, 0.12),
        MetricProfile("disk_io_utilization", "percent", 22, 0.10, hi=100.0),
    ],
    QUEUE: [
        MetricProfile("queue_depth", "messages", 40, 0.25),
        MetricProfile("publish_rate", "msg/s", 80, 0.06),
        MetricProfile("consume_rate", "msg/s", 80, 0.06),
        MetricProfile("consumer_lag_seconds", "s", 0.6, 0.30),
    ],
}


@dataclass(frozen=True)
class BackgroundLog:
    level: LogLevel
    template: str
    per_minute: float  # expected occurrences per minute
    params: dict[str, list] = field(default_factory=dict)


BACKGROUND_LOGS: dict[str, list[BackgroundLog]] = {
    API_GATEWAY: [
        BackgroundLog(LogLevel.INFO, "Request completed method={method} path={path} status=200 duration_ms={dur}", 3.0,
                      {"method": ["GET", "POST"], "path": ["/api/products", "/api/cart", "/api/checkout", "/api/orders"],
                       "dur": [18, 34, 52, 77, 120]}),
        BackgroundLog(LogLevel.INFO, "Health check passed upstreams=4 healthy=4", 0.5),
    ],
    AUTH: [
        BackgroundLog(LogLevel.INFO, "Token validated subject=user-{uid} scopes=checkout,read", 2.0,
                      {"uid": list(range(1000, 1100))}),
        BackgroundLog(LogLevel.INFO, "JWKS cache refreshed keys=3", 0.1),
    ],
    ORDER: [
        BackgroundLog(LogLevel.INFO, "Order created order_id=ord-{oid} items={items} total_cents={total}", 2.0,
                      {"oid": list(range(50000, 59999)), "items": [1, 2, 3, 4], "total": [1299, 4599, 8900, 23450]}),
        BackgroundLog(LogLevel.INFO, "Published order.created to order-queue", 1.0),
    ],
    PAYMENT: [
        BackgroundLog(LogLevel.INFO, "Payment authorised provider=stripe-sim amount_cents={amt} duration_ms={dur}", 2.0,
                      {"amt": [1299, 4599, 8900, 23450], "dur": [41, 55, 63, 88]}),
        BackgroundLog(LogLevel.DEBUG, "Connection returned to pool 'payments-pool'", 0.5),
    ],
    INVENTORY: [
        BackgroundLog(LogLevel.INFO, "Stock reserved sku={sku} qty={qty}", 2.0,
                      {"sku": ["SKU-1042", "SKU-2210", "SKU-3307", "SKU-4120", "SKU-5091"], "qty": [1, 1, 2, 3]}),
        BackgroundLog(LogLevel.INFO, "Stock lookup sku={sku} available={avail}", 1.5,
                      {"sku": ["SKU-1042", "SKU-2210", "SKU-3307", "BNDL-7001"], "avail": [4, 17, 52, 130]}),
    ],
    DATABASE: [
        BackgroundLog(LogLevel.INFO, "checkpoint complete: wrote {buf} buffers", 0.2, {"buf": [812, 1204, 1530, 2210]}),
        BackgroundLog(LogLevel.INFO, "connection authorized: user={user} database=shop", 0.6,
                      {"user": ["orders_rw", "payments_rw", "inventory_rw"]}),
    ],
    QUEUE: [
        BackgroundLog(LogLevel.INFO, "Consumer fulfilment-worker acked {n} messages", 1.0, {"n": [50, 80, 120]}),
    ],
}
