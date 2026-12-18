"""Scenario: inventory-service deployment regression.

Story
-----
At 09:45 inventory-service v2.4.0 ships a refactor of stock reservation for
bundle SKUs. Reserving any ``BNDL-*`` SKU now raises an unhandled
``TypeError`` and returns HTTP 500. order-service surfaces this as failed
checkouts, which is where the page comes from. Stock *lookups* for bundle SKUs
still work, so the bug is specific to the reservation path.

Distractors
-----------
* postgres-primary autovacuum on ``inventory.stock_levels`` spikes DB CPU and
  query latency at 09:38-09:44, finishing just before the deploy.
* payment-service was deployed at 09:25 (TLS library bump) and stays healthy.
* order-queue consumer group rebalance at 09:30 briefly spikes queue depth.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone

from simulator.incidents.base import PlannedDeployment, Scenario, metric_id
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
from simulator.services.catalog import API_GATEWAY, DATABASE, INVENTORY, ORDER, PAYMENT, QUEUE
from simulator.traces import CHECKOUT, PlannedLog, SpanPlan, fail

BAD_DEPLOY = PlannedDeployment(INVENTORY, "2.4.0", 45.0, "s.lim", "9c1e7b3",
                               "Refactor stock reservation to support bundle SKUs")
PAYMENT_DEPLOY = PlannedDeployment(PAYMENT, "5.2.1", 25.0, "m.rahman", "1d84e02",
                                   "Bump TLS library to 3.3.2")
VACUUM_START, VACUUM_END = 38, 44
REBALANCE_START, REBALANCE_END = 30, 33
BUNDLE_SHARE = 1 / 3  # share of checkouts containing a bundle SKU
EXCEPTION = "TypeError: 'NoneType' object is not subscriptable"


def _exception_message(sku: str) -> str:
    return (f"Unhandled exception in POST /v1/reservations: {EXCEPTION} "
            f"at reservations.py:142 in reserve_stock (sku={sku})")


class DeploymentRegression(Scenario):
    scenario_id = "deployment_regression_001"
    incident_type = "deployment_regression"
    difficulty = "medium"
    default_seed = 2001
    start = datetime(2026, 4, 22, 9, 0, tzinfo=timezone.utc)
    onset_minute = 45

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="inventory_deploy", source=S.DEPLOYMENTS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="inventory-service v2.3.7 -> v2.4.0 at 09:45, changing bundle SKU reservation; "
                                       "errors begin immediately after.",
                           record_ids=[BAD_DEPLOY.id]),
            EvidenceSignal(key="inventory_exception_logs", source=S.LOGS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description=f"{EXCEPTION} in reserve_stock for BNDL-* SKUs, only on version 2.4.0."),
            EvidenceSignal(key="inventory_error_rate", source=S.METRICS, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="inventory-service error rate steps from ~0.15% to ~9% exactly at 09:45.",
                           record_ids=[metric_id(INVENTORY, "error_rate")]),
            EvidenceSignal(key="trace_reserve_failure", source=S.TRACES, service=INVENTORY, role=R.ROOT_CAUSE,
                           description="Failing checkout traces end at inventory-service ReserveStock (v2.4.0, BNDL SKU) "
                                       "with no database call."),
            EvidenceSignal(key="order_downstream_errors", source=S.LOGS, service=ORDER, role=R.SYMPTOM,
                           description="order-service CreateOrder failures citing inventory-service 500s."),
            EvidenceSignal(key="checkout_error_rate", source=S.METRICS, service=ORDER, role=R.SYMPTOM,
                           description="order-service (~33%) and api-gateway error rates rise at 09:45.",
                           record_ids=[metric_id(ORDER, "error_rate"), metric_id(API_GATEWAY, "error_rate")]),
            EvidenceSignal(key="downstream_traffic_drop", source=S.METRICS, service=PAYMENT, role=R.SUPPORTING,
                           description="payment request rate and order-queue publish rate drop ~1/3: failed orders "
                                       "never reach payment.",
                           record_ids=[metric_id(PAYMENT, "request_rate"), metric_id(QUEUE, "publish_rate")]),
            EvidenceSignal(key="order_inventory_dependency", source=S.DEPENDENCIES, service=ORDER, role=R.SUPPORTING,
                           description="order-service calls inventory-service synchronously during checkout.",
                           record_ids=[f"{ORDER}->{INVENTORY}"]),
            EvidenceSignal(key="postgres_autovacuum", source=S.LOGS, service=DATABASE, role=R.DISTRACTOR,
                           description="Autovacuum on inventory.stock_levels 09:38-09:44 raised DB CPU/latency but "
                                       "finished before errors began.",
                           record_ids=[metric_id(DATABASE, "cpu_utilization")]),
            EvidenceSignal(key="payment_deploy", source=S.DEPLOYMENTS, service=PAYMENT, role=R.DISTRACTOR,
                           description="payment-service v5.2.1 deployed 20 minutes earlier; its error rate stays flat.",
                           record_ids=[PAYMENT_DEPLOY.id]),
            EvidenceSignal(key="queue_rebalance", source=S.LOGS, service=QUEUE, role=R.DISTRACTOR,
                           description="Consumer group rebalance at 09:30 briefly spiked queue depth, recovered by 09:33.",
                           record_ids=[metric_id(QUEUE, "queue_depth")]),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [PAYMENT_DEPLOY, BAD_DEPLOY]

    # ------------------------------------------------------------------ #
    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        on = self.onset_minute
        after = minute >= on
        if service == INVENTORY:
            if metric == "error_rate" and after:
                return rng.gauss(9.0, 0.8)
            if metric == "latency_p99_ms" and VACUUM_START <= minute <= VACUUM_END:
                return rng.gauss(95, 8)
        if service == ORDER and metric == "error_rate" and after:
            return rng.gauss(BUNDLE_SHARE * 100, 2.5)
        if service == API_GATEWAY and metric == "error_rate" and after:
            return rng.gauss(6.5, 0.6)
        if service == PAYMENT and metric == "request_rate" and after:
            return value * (1 - BUNDLE_SHARE)
        if service == QUEUE:
            if metric in ("publish_rate", "consume_rate") and after:
                return value * (1 - BUNDLE_SHARE)
            if metric == "queue_depth" and REBALANCE_START <= minute < REBALANCE_END:
                return rng.gauss(420, 30)
            if metric == "queue_depth" and minute == REBALANCE_END:
                return rng.gauss(120, 15)
            if metric == "consumer_lag_seconds" and REBALANCE_START <= minute <= REBALANCE_END:
                return rng.gauss(6, 1)
        if service == DATABASE and VACUUM_START <= minute <= VACUUM_END:
            if metric == "cpu_utilization":
                return rng.gauss(68, 4)
            if metric == "disk_io_utilization":
                return rng.gauss(61, 5)
            if metric == "query_latency_p99_ms":
                return rng.gauss(55, 6)
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if kind != CHECKOUT or minute < self.onset_minute:
            return None
        reserve = plan.find(INVENTORY, "ReserveStock")
        create = plan.find(ORDER, "CreateOrder")
        assert reserve is not None and create is not None
        sku = reserve.attributes["sku"]
        if not sku.startswith("BNDL-"):
            return None
        reserve.self_ms = rng.uniform(2, 5)
        reserve.children = []  # crashes before touching the database
        reserve.attributes["error.type"] = "TypeError"
        fail(plan, reserve)
        reserve.logs.append(PlannedLog(INVENTORY, LogLevel.ERROR, _exception_message(sku),
                                       attributes={"sku": sku, "exception": "TypeError", "code.lineno": 142},
                                       signal_key="inventory_exception_logs"))
        create.logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                      f"CreateOrder failed: inventory-service POST /v1/reservations returned 500 (sku={sku})",
                                      attributes={"sku": sku, "upstream": INVENTORY},
                                      signal_key="order_downstream_errors"))
        return "trace_reserve_failure"

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        d = BAD_DEPLOY
        logs.append(PlannedLog(INVENTORY, LogLevel.INFO, f"Starting inventory-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.02, signal_key="inventory_deploy"))
        logs.append(PlannedLog(INVENTORY, LogLevel.INFO, "Readiness probe passed; serving traffic", minute=d.minute + 0.3))

        # Unsampled traffic: more of the same exception and downstream errors.
        for minute in range(on, end):
            for _ in range(rng.randint(5, 9)):
                sku = rng.choice(["BNDL-7001", "BNDL-7002"])
                t = minute + rng.random()
                logs.append(PlannedLog(INVENTORY, LogLevel.ERROR, _exception_message(sku), minute=t,
                                       attributes={"sku": sku, "exception": "TypeError", "code.lineno": 142},
                                       signal_key="inventory_exception_logs"))
                logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                       f"CreateOrder failed: inventory-service POST /v1/reservations returned 500 (sku={sku})",
                                       minute=t + 0.001, attributes={"sku": sku, "upstream": INVENTORY},
                                       signal_key="order_downstream_errors"))

        # Distractor: payment-service rollout chatter.
        p = PAYMENT_DEPLOY
        logs.append(PlannedLog(PAYMENT, LogLevel.INFO, f"Starting payment-service v{p.version} (commit {p.commit_sha})",
                               minute=p.minute + 0.05))

        # Distractor: autovacuum.
        logs.append(PlannedLog(DATABASE, LogLevel.INFO,
                               'automatic vacuum of table "shop.inventory.stock_levels" started',
                               minute=VACUUM_START + 0.1, signal_key="postgres_autovacuum"))
        for i, m in enumerate([39.4, 40.9, 42.3]):
            logs.append(PlannedLog(DATABASE, LogLevel.WARN,
                                   f"checkpoints are occurring too frequently ({20 + i * 3} seconds apart)",
                                   minute=m, signal_key="postgres_autovacuum"))
        logs.append(PlannedLog(DATABASE, LogLevel.INFO,
                               'automatic vacuum of table "shop.inventory.stock_levels": index scans: 1, '
                               'pages: 18233 removed, 412907 remain; elapsed: 371.2 s',
                               minute=VACUUM_END + 0.2, signal_key="postgres_autovacuum"))

        # Distractor: queue consumer rebalance.
        logs.append(PlannedLog(QUEUE, LogLevel.WARN, "Consumer group fulfilment rebalance started members=3",
                               minute=REBALANCE_START + 0.1, signal_key="queue_rebalance"))
        logs.append(PlannedLog(QUEUE, LogLevel.INFO, "Consumer group fulfilment rebalance completed members=3",
                               minute=REBALANCE_END - 0.4, signal_key="queue_rebalance"))
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0422-01",
            title="Checkout failures on order-service",
            description=("Customers report that checkout fails for some orders. order-service CreateOrder is "
                         "returning HTTP 500 for roughly a third of requests since shortly before the page."),
            severity=Severity.SEV2,
            affected_service=ORDER,
            detected_at=self.at(self.onset_minute + 7),
            symptoms=["order-service error_rate ~33%", "api-gateway /api/checkout 5xx elevated"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("Checkout is failing for about a third of orders and order-service is returning "
                             "HTTP 500s. Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="deployment_regression",
                service=INVENTORY,
                component="inventory-service v2.4.0 reserve_stock (reservations.py:142)",
                summary=("The inventory-service v2.4.0 deployment at 09:45 introduced a bug in bundle SKU stock "
                         "reservation: reserve_stock raises TypeError for every BNDL-* SKU and returns HTTP 500. "
                         "order-service propagates the failure, so checkouts containing a bundle fail."),
            ),
            contributing_factors=[
                "No canary or staged rollout: v2.4.0 went to 100% of traffic at once.",
                "Bundle SKU reservation path lacked test coverage (lookups for the same SKUs still succeed).",
            ],
            required_evidence=["inventory_deploy", "inventory_exception_logs", "inventory_error_rate",
                               "trace_reserve_failure"],
            supporting_evidence=["order_downstream_errors", "checkout_error_rate", "downstream_traffic_drop",
                                 "order_inventory_dependency"],
            distractors=["postgres_autovacuum", "payment_deploy", "queue_rebalance"],
            incorrect_conclusions=[
                IncorrectConclusion(category="database_server_overload", service=DATABASE,
                                    why_wrong="Autovacuum ended at 09:44 and DB metrics are normal while errors continue; "
                                              "failing ReserveStock spans never reach the database."),
                IncorrectConclusion(category="deployment_regression", service=PAYMENT,
                                    why_wrong="payment-service error rate is flat after its 09:25 deploy; its traffic only "
                                              "drops because fewer orders reach it."),
                IncorrectConclusion(category="queue_backlog", service=QUEUE,
                                    why_wrong="The rebalance spike resolved by 09:33, 12 minutes before errors began."),
                IncorrectConclusion(category="application_bug", service=ORDER,
                                    why_wrong="order-service only propagates 500s returned by inventory-service."),
            ],
            recommended_actions=[
                "Roll back inventory-service to v2.3.7 (requires human approval).",
                "Fix the None handling in reserve_stock for bundle SKUs and add a regression test.",
                "Introduce canary deployments with automatic error-rate checks for inventory-service.",
                "Monitor order-service and inventory-service error rates to confirm recovery after rollback.",
            ],
        )
