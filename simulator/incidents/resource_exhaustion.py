"""Scenario: inventory-service memory exhaustion (unbounded in-process cache).

Story
-----
inventory-service keeps an in-process stock cache with no size limit or
eviction. At 11:22 the nightly catalog sync imports a seasonal catalogue of
~48,000 new SKUs and the cache starts filling. Memory climbs steadily from
~46% to the container limit over half an hour; from ~11:40 the JVM spends more
and more time in full GC (latency and CPU rise). At 11:52 the first pod is
OOMKilled; pods then crash and restart in a loop, each refilling the cache.
Requests in flight on a dying pod fail with connection resets / 503.

Nothing was deployed to inventory-service and its request rate is flat.

Distractors
-----------
* order-service v3.8.1 deployed at 11:45, seven minutes before the first
  OOMKill (adds an order-notes field; order-service is healthy).
* postgres-primary replication lag warnings at 11:30-11:34 (standby catching up
  after a checkpoint; resolved, primary unaffected).
* payment-service logs occasional provider 429 retries all window long.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone

from simulator.incidents.base import PlannedDeployment, Scenario, metric_id, ramp
from simulator.models import (
    EvidenceRole,
    EvidenceSignal,
    EvidenceSource,
    ExpectedDiagnosis,
    IncidentReport,
    IncorrectConclusion,
    LogLevel,
    RootCause,
    Severity,
)
from simulator.services.catalog import API_GATEWAY, DATABASE, INVENTORY, ORDER, PAYMENT
from simulator.traces import BROWSE, CHECKOUT, PlannedLog, SpanPlan, fail

SYNC_MINUTE = 22
GC_START = 40
LIMIT = "2Gi"
PODS = ["inventory-service-7c9d4-a1", "inventory-service-7c9d4-b2", "inventory-service-7c9d4-c3"]
RESET_RATE = 0.14  # share of inventory calls failing after the first OOMKill
CACHE_ENTRIES_BEFORE = 31_500
CACHE_ENTRIES_NEW = 48_210
REPLICATION_START, REPLICATION_END = 30, 34

ORDER_DEPLOY = PlannedDeployment(ORDER, "3.8.1", 45.0, "a.tan", "e41b9d0", "Add optional order notes field")


def _oom_minutes() -> list[float]:
    """First OOMKill at onset, then the restart loop (each pod refills the cache and dies again)."""
    out, m, i = [], 52.0, 0
    while m < 90:
        out.append(m)
        m += 3.0 + (i % 3) * 0.7
        i += 1
    return out


class ResourceExhaustion(Scenario):
    scenario_id = "resource_exhaustion_001"
    incident_type = "resource_exhaustion"
    difficulty = "medium"
    default_seed = 4001
    start = datetime(2026, 6, 3, 11, 0, tzinfo=timezone.utc)
    onset_minute = 52

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="inventory_memory_growth", source=S.METRICS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="inventory-service memory_utilization climbs from ~46% at 11:22 to ~97% by "
                                       "11:51, then saw-tooths as pods restart.",
                           record_ids=[metric_id(INVENTORY, "memory_utilization")]),
            EvidenceSignal(key="oom_kill_logs", source=S.LOGS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description=f"Containers OOMKilled at the {LIMIT} memory limit from 11:52, repeatedly."),
            EvidenceSignal(key="gc_pressure_logs", source=S.LOGS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="Full GC pauses of 0.5-3s with heap nearly full from ~11:40."),
            EvidenceSignal(key="stock_cache_growth_logs", source=S.LOGS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="Stock cache size grows without bound (no eviction policy) after the catalog "
                                       "sync loads 48,210 new SKUs."),
            EvidenceSignal(key="catalog_sync_trigger", source=S.LOGS, service=INVENTORY, role=R.SUPPORTING,
                           description="Catalog sync at 11:22 imported a large seasonal catalogue."),
            EvidenceSignal(key="inventory_gc_cpu_latency", source=S.METRICS, service=INVENTORY, role=R.SUPPORTING,
                           description="inventory-service CPU and p99 latency rise with GC pressure from ~11:40 while "
                                       "request rate stays flat.",
                           record_ids=[metric_id(INVENTORY, "cpu_utilization"), metric_id(INVENTORY, "latency_p99_ms"),
                                       metric_id(INVENTORY, "request_rate")]),
            EvidenceSignal(key="trace_inventory_gc_resets", source=S.TRACES, service=INVENTORY, role=R.SUPPORTING,
                           description="Traces show inventory-service spans stalling for hundreds of ms (GC) and, "
                                       "after 11:52, failing with connection resets."),
            EvidenceSignal(key="inventory_errors", source=S.METRICS, service=INVENTORY, role=R.SYMPTOM,
                           description="inventory-service, order-service and api-gateway error rates rise at 11:52.",
                           record_ids=[metric_id(INVENTORY, "error_rate"), metric_id(ORDER, "error_rate"),
                                       metric_id(API_GATEWAY, "error_rate")]),
            EvidenceSignal(key="order_inventory_reset_logs", source=S.LOGS, service=ORDER, role=R.SYMPTOM,
                           description="order-service CreateOrder failures: connection reset by inventory-service."),
            EvidenceSignal(key="order_service_deploy", source=S.DEPLOYMENTS, service=ORDER, role=R.DISTRACTOR,
                           description="order-service v3.8.1 deployed 7 minutes before the first OOMKill; its own "
                                       "memory and latency are normal.",
                           record_ids=[ORDER_DEPLOY.id]),
            EvidenceSignal(key="replication_lag_warnings", source=S.LOGS, service=DATABASE, role=R.DISTRACTOR,
                           description="Standby replication lag warnings at 11:30-11:34, resolved; primary healthy.",
                           record_ids=[metric_id(DATABASE, "disk_io_utilization")]),
            EvidenceSignal(key="provider_retry_noise", source=S.LOGS, service=PAYMENT, role=R.DISTRACTOR,
                           description="Occasional payment provider 429 retries all window long."),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [ORDER_DEPLOY]

    # ------------------------------------------------------------------ #
    def _gc_severity(self, minute: float) -> float:
        """0 before GC pressure, rising to 1 at the first OOMKill, then stays high."""
        return ramp(minute, GC_START, self.onset_minute, 0.0, 1.0)

    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        on = self.onset_minute
        if service == INVENTORY:
            if metric == "memory_utilization" and minute >= SYNC_MINUTE:
                if minute < on:
                    return ramp(minute, SYNC_MINUTE, on - 1, value, 97.5) + rng.gauss(0, 0.4)
                return 70 + ((minute - on) % 4) * 8 + rng.gauss(0, 1.2)
            if metric == "cpu_utilization" and minute >= GC_START:
                return value + 40 * self._gc_severity(minute) + rng.gauss(0, 2)
            if metric == "latency_p99_ms" and minute >= GC_START:
                return value + 1400 * self._gc_severity(minute) + rng.gauss(0, 60)
            if metric == "latency_p50_ms" and minute >= GC_START:
                return value + 120 * self._gc_severity(minute)
            if metric == "error_rate" and minute >= on:
                return rng.gauss(RESET_RATE * 100, 1.5)
        if service == ORDER and minute >= on:
            if metric == "error_rate":
                return rng.gauss(RESET_RATE * 100, 1.5)
            if metric == "latency_p99_ms":
                return value + 1300
        if service == API_GATEWAY and minute >= on and metric == "error_rate":
            return rng.gauss(RESET_RATE * 100 * 0.8, 1.0)
        if service == DATABASE:
            if metric == "disk_io_utilization" and REPLICATION_START <= minute <= REPLICATION_END:
                return rng.gauss(57, 4)
            if metric == "active_connections" and minute >= on:
                return value + rng.uniform(0, 12)  # restarted pods re-open their pools
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if minute < GC_START:
            return None
        op = "ReserveStock" if kind == CHECKOUT else "GetStock"
        span = plan.find(INVENTORY, op)
        assert span is not None
        pod = rng.choice(PODS)
        span.attributes["k8s.pod.name"] = pod
        span.self_ms += rng.uniform(80, 900) * self._gc_severity(minute)
        if minute >= self.onset_minute and rng.random() < RESET_RATE:
            span.self_ms = rng.uniform(5, 400)
            span.children = []
            span.attributes["error.type"] = "ConnectionReset"
            fail(plan, span, http_status=503)
            if kind == CHECKOUT:
                create = plan.find(ORDER, "CreateOrder")
                assert create is not None
                create.logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                              f"CreateOrder failed: inventory-service POST /v1/reservations "
                                              f"connection reset by peer (pod={pod})",
                                              attributes={"upstream": INVENTORY, "pod": pod},
                                              signal_key="order_inventory_reset_logs"))
        return "trace_inventory_gc_resets" if kind in (CHECKOUT, BROWSE) else None

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        logs.append(PlannedLog(INVENTORY, LogLevel.INFO,
                               f"Catalog sync started source=merch-catalog season=winter-2026",
                               minute=SYNC_MINUTE - 0.6, signal_key="catalog_sync_trigger"))
        logs.append(PlannedLog(INVENTORY, LogLevel.INFO,
                               f"Catalog sync completed new_skus={CACHE_ENTRIES_NEW} updated_skus=2210 "
                               f"duration_s=34",
                               minute=SYNC_MINUTE, signal_key="catalog_sync_trigger"))

        # Cache size reports every 4 minutes until the first crash.
        m = SYNC_MINUTE + 1.0
        while m < on:
            frac = (m - SYNC_MINUTE) / (on - SYNC_MINUTE)
            entries = int(CACHE_ENTRIES_BEFORE + CACHE_ENTRIES_NEW * 2.6 * frac)
            heap = int(820 + 1180 * frac)
            logs.append(PlannedLog(INVENTORY, LogLevel.INFO,
                                   f"Stock cache stats entries={entries} heap_used_mb={heap} evictions=0 "
                                   f"(max_entries=unbounded)",
                                   minute=m + rng.random() * 0.2, attributes={"cache": "stock-levels"},
                                   signal_key="stock_cache_growth_logs"))
            m += 4

        # GC pressure from GC_START, getting worse.
        m = GC_START + rng.random()
        while m < end:
            sev = max(0.3, self._gc_severity(m))
            pause = round(0.4 + 2.6 * sev * rng.uniform(0.6, 1.0), 2)
            logs.append(PlannedLog(INVENTORY, LogLevel.WARN,
                                   f"GC pause {pause}s (full collection) heap_after={int(88 + 9 * sev)}% "
                                   f"pod={rng.choice(PODS)}",
                                   minute=m, attributes={"gc": "full"}, signal_key="gc_pressure_logs"))
            m += max(0.3, 2.0 - 1.6 * sev) * rng.uniform(0.7, 1.3)

        # OOMKill / restart loop.
        for i, m in enumerate(_oom_minutes()):
            pod = PODS[i % len(PODS)]
            logs.append(PlannedLog(INVENTORY, LogLevel.ERROR,
                                   f"Container inventory-service in pod {pod} terminated: OOMKilled "
                                   f"(memory limit {LIMIT}) restart_count={i // len(PODS) + 1}",
                                   minute=m, attributes={"pod": pod, "reason": "OOMKilled"},
                                   signal_key="oom_kill_logs"))
            logs.append(PlannedLog(INVENTORY, LogLevel.INFO, f"Starting inventory-service v2.3.7 pod={pod}",
                                   minute=m + 0.25))
            logs.append(PlannedLog(INVENTORY, LogLevel.INFO, f"Warming stock cache from postgres pod={pod}",
                                   minute=m + 0.3, signal_key="stock_cache_growth_logs"))

        # Unsampled traffic: connection resets seen by callers.
        for minute in range(on, end):
            for _ in range(rng.randint(2, 5)):
                pod = rng.choice(PODS)
                logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                       f"CreateOrder failed: inventory-service POST /v1/reservations "
                                       f"connection reset by peer (pod={pod})",
                                       minute=minute + rng.random(), attributes={"upstream": INVENTORY, "pod": pod},
                                       signal_key="order_inventory_reset_logs"))

        # Distractor: order-service rollout.
        d = ORDER_DEPLOY
        logs.append(PlannedLog(ORDER, LogLevel.INFO, f"Starting order-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.05))
        logs.append(PlannedLog(ORDER, LogLevel.INFO, "Readiness probe passed; serving traffic", minute=d.minute + 0.5))

        # Distractor: replication lag on the standby.
        for i, m in enumerate([30.4, 31.6, 32.9, 33.8]):
            logs.append(PlannedLog(DATABASE, LogLevel.WARN,
                                   f"replication lag on standby postgres-replica-1: {[4.1, 9.8, 12.4, 6.0][i]}s "
                                   f"behind primary",
                                   minute=m, signal_key="replication_lag_warnings"))
        logs.append(PlannedLog(DATABASE, LogLevel.INFO, "standby postgres-replica-1 caught up with primary",
                               minute=REPLICATION_END + 0.5, signal_key="replication_lag_warnings"))

        # Distractor: provider retry noise all window long.
        m = rng.uniform(0, 6)
        while m < end:
            logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                   "Provider stripe-sim returned 429; retrying idempotent request attempt=2",
                                   minute=m, signal_key="provider_retry_noise"))
            m += rng.uniform(6, 12)
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0603-01",
            title="Intermittent checkout and product page errors",
            description=("Customers intermittently get errors on checkout and product pages, and pages that do "
                         "load are slow. api-gateway reports elevated 5xx responses."),
            severity=Severity.SEV2,
            affected_service=API_GATEWAY,
            detected_at=self.at(self.onset_minute + 6),
            symptoms=["api-gateway error_rate ~11%", "order-service CreateOrder failures",
                      "slow product pages"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("Customers intermittently see errors on checkout and product pages, and pages are "
                             "slow. Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="resource_exhaustion",
                service=INVENTORY,
                component="inventory-service in-process stock cache (unbounded, no eviction)",
                summary=("inventory-service's in-process stock cache has no size limit. After the 11:22 catalog "
                         "sync added ~48k SKUs, it grew until the containers hit their 2Gi memory limit: GC "
                         "pressure from ~11:40 slowed requests, and from 11:52 pods are OOMKilled in a restart loop, "
                         "resetting in-flight requests from order-service and api-gateway."),
            ),
            contributing_factors=[
                "No memory-based alert fired before the first OOMKill.",
                "The catalog sync size was ~2.5x the usual import with no capacity check.",
            ],
            required_evidence=["inventory_memory_growth", "oom_kill_logs", "gc_pressure_logs",
                               "stock_cache_growth_logs"],
            supporting_evidence=["catalog_sync_trigger", "inventory_gc_cpu_latency", "trace_inventory_gc_resets",
                                 "inventory_errors", "order_inventory_reset_logs"],
            distractors=["order_service_deploy", "replication_lag_warnings", "provider_retry_noise"],
            incorrect_conclusions=[
                IncorrectConclusion(category="deployment_regression", service=ORDER,
                                    why_wrong="order-service is healthy after its deploy; its errors are connection "
                                              "resets from inventory-service."),
                IncorrectConclusion(category="database_server_overload", service=DATABASE,
                                    why_wrong="The replication lag was on the standby, resolved by 11:35, and the "
                                              "primary's latency and CPU are normal."),
                IncorrectConclusion(category="traffic_spike", service=INVENTORY,
                                    why_wrong="inventory-service request rate is flat; memory grows without more load."),
                IncorrectConclusion(category="deployment_regression", service=INVENTORY,
                                    why_wrong="Nothing was deployed to inventory-service; it runs v2.3.7 throughout."),
            ],
            recommended_actions=[
                "Raise the inventory-service memory limit or scale out temporarily to stop the restart loop "
                "(requires human approval).",
                "Bound the stock cache (max entries / LRU eviction) and size it for the full catalogue.",
                "Alert on memory_utilization and GC pause time before the container limit is reached.",
                "Monitor inventory-service restarts and error rate to confirm recovery.",
            ],
        )
