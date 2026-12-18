"""Scenario: payment-service database connection pool exhaustion.

Story
-----
At 13:48 the ``settlement-reconciliation`` batch job starts inside
payment-service with 16 workers. Each worker holds a connection from the
request-path pool ``payments-pool`` (size 20) for a long-running transaction.
From 13:50 checkout requests queue for a connection; ~38% time out after 5s
and return HTTP 500.

The PostgreSQL server itself is healthy (connections well under
``max_connections``, CPU normal) and traffic is flat, so this is a
service-level pool problem, not a database outage or load spike.

Distractors
-----------
* order-service was deployed 9 minutes before onset (timing coincidence only).
* auth-service logs token-cache-miss warnings all window long (pre-existing noise).
* api-gateway logged a few upstream connection resets 15-20 minutes before
  onset (transient, unrelated network blip).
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
from simulator.services.catalog import API_GATEWAY, AUTH, DATABASE, INVENTORY, ORDER, PAYMENT, QUEUE
from simulator.traces import CHECKOUT, PlannedLog, SpanPlan, fail

POOL = "payments-pool"
POOL_SIZE = 20
JOB_START = 48.0
TIMEOUT_MS = 5000
FAILURE_RATE = 0.38

DISTRACTOR_DEPLOY = PlannedDeployment(ORDER, "3.9.0", 41.0, "j.okafor", "4f2a9c1",
                                      "Add gift-wrap option to order summary page")


class DbConnectionExhaustion(Scenario):
    scenario_id = "db_connection_exhaustion_001"
    incident_type = "database_connection_exhaustion"
    difficulty = "medium"
    default_seed = 1001
    start = datetime(2026, 3, 10, 13, 0, tzinfo=timezone.utc)
    onset_minute = 50

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="pool_timeout_logs", source=S.LOGS, service=PAYMENT, role=R.ROOT_CAUSE,
                           description=f"Repeated 'Timeout acquiring connection from pool {POOL}' errors at 20/20 in use."),
            EvidenceSignal(key="pool_near_capacity_logs", source=S.LOGS, service=PAYMENT, role=R.SUPPORTING,
                           description="Pool near-capacity warnings in the two minutes before errors start."),
            EvidenceSignal(key="payment_pool_saturation", source=S.METRICS, service=PAYMENT, role=R.ROOT_CAUSE,
                           description="db_pool_in_use pinned at pool size (20) and db_pool_wait_ms jumps to ~4-5s.",
                           record_ids=[metric_id(PAYMENT, "db_pool_in_use"), metric_id(PAYMENT, "db_pool_wait_ms")]),
            EvidenceSignal(key="trace_pool_wait", source=S.TRACES, service=PAYMENT, role=R.ROOT_CAUSE,
                           description="Checkout traces spend seconds in payment-service db.acquire_connection; "
                                       "failing ones time out at 5000ms."),
            EvidenceSignal(key="batch_job_running", source=S.LOGS, service=PAYMENT, role=R.ROOT_CAUSE,
                           description="settlement-reconciliation job started at 13:48 with 16 workers on payments-pool."),
            EvidenceSignal(key="payment_error_rate", source=S.METRICS, service=PAYMENT, role=R.SYMPTOM,
                           description="payment-service error rate ~38% and p99 latency ~5s.",
                           record_ids=[metric_id(PAYMENT, "error_rate"), metric_id(PAYMENT, "latency_p99_ms")]),
            EvidenceSignal(key="payment_500_logs", source=S.LOGS, service=PAYMENT, role=R.SYMPTOM,
                           description="POST /v1/charges returning 500 with PoolTimeoutError."),
            EvidenceSignal(key="db_server_healthy", source=S.METRICS, service=DATABASE, role=R.SUPPORTING,
                           description="postgres-primary connections ~72/200 and CPU normal: the server is not exhausted.",
                           record_ids=[metric_id(DATABASE, "active_connections"), metric_id(DATABASE, "cpu_utilization")]),
            EvidenceSignal(key="traffic_stable", source=S.METRICS, service=PAYMENT, role=R.SUPPORTING,
                           description="payment-service request rate unchanged: not a load spike.",
                           record_ids=[metric_id(PAYMENT, "request_rate")]),
            EvidenceSignal(key="other_pools_healthy", source=S.METRICS, service=ORDER, role=R.SUPPORTING,
                           description="orders-pool and inventory-pool usage normal: only payments-pool is affected.",
                           record_ids=[metric_id(ORDER, "db_pool_in_use"), metric_id(INVENTORY, "db_pool_in_use")]),
            EvidenceSignal(key="payment_db_dependency", source=S.DEPENDENCIES, service=PAYMENT, role=R.SUPPORTING,
                           description="payment-service depends on postgres-primary.",
                           record_ids=[f"{PAYMENT}->{DATABASE}"]),
            EvidenceSignal(key="order_service_deploy", source=S.DEPLOYMENTS, service=ORDER, role=R.DISTRACTOR,
                           description="order-service v3.9.0 deployed 9 minutes before onset; UI-only change, "
                                       "order-service pool/latency unaffected before payment errors begin.",
                           record_ids=[DISTRACTOR_DEPLOY.id]),
            EvidenceSignal(key="auth_cache_warnings", source=S.LOGS, service=AUTH, role=R.DISTRACTOR,
                           description="Token cache miss warnings present for the whole window, before and after onset."),
            EvidenceSignal(key="gateway_conn_reset", source=S.LOGS, service=API_GATEWAY, role=R.DISTRACTOR,
                           description="A few upstream connection resets to inventory-service at 13:30-13:35, "
                                       "all retried successfully."),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [DISTRACTOR_DEPLOY]

    # ------------------------------------------------------------------ #
    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        on = self.onset_minute
        if service == PAYMENT:
            if metric == "db_pool_in_use" and minute >= JOB_START:
                return ramp(minute, JOB_START, on, 16, POOL_SIZE)
            if metric == "db_pool_wait_ms" and minute >= JOB_START:
                if minute < on:
                    return rng.uniform(40, 400)
                return rng.gauss(4300, 350)
            if metric == "error_rate" and minute >= on:
                return ramp(minute, on, on + 3, 6, FAILURE_RATE * 100) + rng.gauss(0, 2.5)
            if metric == "latency_p99_ms" and minute >= on:
                return rng.gauss(5050, 60)
            if metric == "latency_p50_ms" and minute >= on:
                return rng.gauss(1700, 250)
            if metric == "cpu_utilization" and minute >= JOB_START:
                return value + 6
        if service == ORDER and minute >= on:
            if metric == "error_rate":
                return ramp(minute, on, on + 3, 5, 36) + rng.gauss(0, 2.5)
            if metric == "latency_p99_ms":
                return rng.gauss(5150, 70)
        if service == API_GATEWAY and minute >= on:
            if metric == "error_rate":
                return ramp(minute, on, on + 3, 1.5, 7.4) + rng.gauss(0, 0.6)
            if metric == "latency_p99_ms":
                return rng.gauss(2400, 180)
        if service == DATABASE and minute >= JOB_START:
            if metric == "active_connections":
                return value + 14
            if metric == "query_latency_p99_ms":
                return rng.gauss(38, 4)
            if metric == "cpu_utilization":
                return value + 7
        if service == QUEUE and metric in ("publish_rate", "consume_rate") and minute >= on:
            return value * (1 - FAILURE_RATE)
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if kind != CHECKOUT or minute < JOB_START:
            return None
        acquire = plan.find(PAYMENT, "db.acquire_connection")
        charge = plan.find(PAYMENT, "ChargePayment")
        assert acquire is not None and charge is not None
        if minute < self.onset_minute:
            acquire.self_ms = rng.uniform(50, 300)
            return "trace_pool_wait"
        if rng.random() < FAILURE_RATE:
            acquire.self_ms = TIMEOUT_MS + rng.uniform(0, 5)
            acquire.attributes["error.type"] = "PoolTimeoutError"
            fail(plan, acquire)
            charge.attributes["http.status_code"] = 500
            waiting = rng.randint(25, 45)
            acquire.logs.append(PlannedLog(
                PAYMENT, LogLevel.ERROR,
                f"Timeout acquiring connection from pool '{POOL}' after {TIMEOUT_MS}ms "
                f"(in_use={POOL_SIZE}/{POOL_SIZE}, waiting={waiting})",
                attributes={"pool": POOL, "in_use": POOL_SIZE, "waiting": waiting},
                signal_key="pool_timeout_logs"))
            charge.logs.append(PlannedLog(
                PAYMENT, LogLevel.ERROR, "POST /v1/charges failed status=500 error=PoolTimeoutError",
                attributes={"http.status_code": 500}, signal_key="payment_500_logs"))
        else:
            acquire.self_ms = rng.uniform(600, 3200)
        return "trace_pool_wait"

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        logs.append(PlannedLog(PAYMENT, LogLevel.INFO,
                               f"Scheduled job settlement-reconciliation started workers=16 batch_size=5000 pool={POOL}",
                               minute=JOB_START, attributes={"job": "settlement-reconciliation", "workers": 16},
                               signal_key="batch_job_running"))
        processed = 0
        m = JOB_START + 3
        while m < end:
            processed += rng.randint(14000, 19000)
            logs.append(PlannedLog(PAYMENT, LogLevel.INFO,
                                   f"settlement-reconciliation progress processed_rows={processed}/480000 "
                                   f"elapsed_s={int((m - JOB_START) * 60)}",
                                   minute=m, attributes={"job": "settlement-reconciliation"},
                                   signal_key="batch_job_running"))
            m += 3

        for i in range(4):
            in_use, waiting = 18 + min(i, 1), 2 + i * 3
            logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                   f"Connection pool '{POOL}' near capacity in_use={in_use}/{POOL_SIZE} waiting={waiting}",
                                   minute=JOB_START + 0.5 + i * 0.4, attributes={"pool": POOL},
                                   signal_key="pool_near_capacity_logs"))

        # Unsampled requests fail too; traces are only a sample of traffic.
        for minute in range(on, end):
            for _ in range(rng.randint(4, 8)):
                waiting = rng.randint(25, 45)
                logs.append(PlannedLog(PAYMENT, LogLevel.ERROR,
                                       f"Timeout acquiring connection from pool '{POOL}' after {TIMEOUT_MS}ms "
                                       f"(in_use={POOL_SIZE}/{POOL_SIZE}, waiting={waiting})",
                                       minute=minute + rng.random(),
                                       attributes={"pool": POOL, "in_use": POOL_SIZE, "waiting": waiting},
                                       signal_key="pool_timeout_logs"))

        # Distractor: order-service rollout chatter (untagged, the deployment record carries the signal).
        d = DISTRACTOR_DEPLOY
        logs.append(PlannedLog(ORDER, LogLevel.INFO, f"Starting order-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.1))
        logs.append(PlannedLog(ORDER, LogLevel.INFO, "Readiness probe passed; serving traffic", minute=d.minute + 0.6))

        # Distractor: auth token cache misses, constant through the window.
        m = rng.uniform(0, 5)
        while m < end:
            ratio = round(rng.uniform(0.12, 0.19), 2)
            logs.append(PlannedLog(AUTH, LogLevel.WARN,
                                   f"Token cache miss ratio elevated miss_ratio={ratio}, fetching JWKS from identity provider",
                                   minute=m, signal_key="auth_cache_warnings"))
            m += rng.uniform(5, 9)

        # Distractor: transient network resets well before onset.
        for i in range(4):
            logs.append(PlannedLog(API_GATEWAY, LogLevel.WARN,
                                   "Upstream connection reset by peer upstream=inventory-service attempt=1; retry succeeded",
                                   minute=30 + i * 1.3 + rng.random() * 0.5, signal_key="gateway_conn_reset"))
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0310-01",
            title="Elevated HTTP 500 errors on payment-service",
            description=("Payment requests are failing intermittently. The problem started recently and is "
                         "affecting checkout transactions. Error rate on payment-service is around 38%."),
            severity=Severity.SEV1,
            affected_service=PAYMENT,
            detected_at=self.at(self.onset_minute + 6),
            symptoms=["payment-service error_rate ~38%", "checkout p99 latency ~5s", "customer checkout failures"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("The payment service is experiencing elevated HTTP 500 errors. "
                             "Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="database_connection_exhaustion",
                service=PAYMENT,
                component=POOL,
                summary=("payment-service's database connection pool 'payments-pool' (size 20) is exhausted. "
                         "The settlement-reconciliation batch job started at 13:48 with 16 workers holding "
                         "long-running transactions on the same pool, so checkout requests wait for connections "
                         "and time out after 5s, returning HTTP 500."),
            ),
            contributing_factors=[
                "Batch job shares the request-path connection pool instead of using an isolated pool.",
                "Pool size of 20 leaves little headroom when 16 connections are held by batch workers.",
            ],
            required_evidence=["pool_timeout_logs", "payment_pool_saturation", "trace_pool_wait", "batch_job_running"],
            supporting_evidence=["pool_near_capacity_logs", "db_server_healthy", "traffic_stable",
                                 "other_pools_healthy", "payment_db_dependency"],
            distractors=["order_service_deploy", "auth_cache_warnings", "gateway_conn_reset"],
            incorrect_conclusions=[
                IncorrectConclusion(category="deployment_regression", service=ORDER,
                                    why_wrong="Only a timing coincidence; the change is UI-only and errors originate "
                                              "in payment-service pool acquisition."),
                IncorrectConclusion(category="database_server_overload", service=DATABASE,
                                    why_wrong="postgres-primary has ~72/200 connections and normal CPU; other pools are healthy."),
                IncorrectConclusion(category="network_failure", service=API_GATEWAY,
                                    why_wrong="Connection resets were transient, 15+ minutes before onset, and retried successfully."),
                IncorrectConclusion(category="traffic_spike", service=PAYMENT,
                                    why_wrong="Request rate is flat across the window."),
            ],
            recommended_actions=[
                "Pause or reschedule the settlement-reconciliation job (requires human approval).",
                "Give batch workloads a dedicated, capped connection pool separate from the request path.",
                "Alert on payments-pool utilisation and connection wait time.",
                "Monitor payment-service error rate and pool wait time to confirm recovery.",
            ],
        )
