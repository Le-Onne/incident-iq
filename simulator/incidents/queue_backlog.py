"""Scenario: order-queue backlog caused by a poison message.

Story
-----
At 19:42 order-service publishes an ``order.created`` event for a gift-card-only
order with an empty ``items`` list. The fulfilment-worker consumers of
order-queue crash on it (``KeyError: 'sku'``); the broker requeues the message
and redelivers it to the next consumer, which crashes too. With no dead-letter
policy the consumers spend all their time crash-looping on one message, so
consumption collapses from ~80 msg/s to ~4 msg/s while publishing continues.

The queue grows by ~4,500 messages a minute until it hits its 100,000 message
max-length at 20:04. From then on the broker rejects publishes
(overflow=reject-publish) and order-service fails every checkout with 503.

Distractors
-----------
* payment-service v5.2.1 deployed at 19:38 (logging library upgrade); healthy.
* auth-service latency blip at 19:25-19:29 while its JWKS endpoint was slow.
* postgres-primary checkpoint I/O spike at 19:55-19:58.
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
from simulator.services.catalog import API_GATEWAY, AUTH, DATABASE, ORDER, PAYMENT, QUEUE
from simulator.traces import CHECKOUT, PlannedLog, SpanPlan, fail

POISON_ID = "msg-ord-58812"
POISON_ORDER = "ord-58812"
MAX_LENGTH = 100_000
FULL_MINUTE = 64
WORKERS = ["fulfilment-worker-1", "fulfilment-worker-2", "fulfilment-worker-3"]
AUTH_BLIP_START, AUTH_BLIP_END = 25, 29
CHECKPOINT_START, CHECKPOINT_END = 55, 58

PAYMENT_DEPLOY = PlannedDeployment(PAYMENT, "5.2.1", 38.0, "r.patel", "52c9e1a", "Upgrade structured logging library")


def _rejected_message(order_id: str) -> str:
    return (f"Publish order.created rejected by order-queue: queue full (x-max-length={MAX_LENGTH}, "
            f"overflow=reject-publish); order {order_id} rolled back")


class QueueBacklog(Scenario):
    scenario_id = "queue_backlog_001"
    incident_type = "queue_backlog"
    difficulty = "hard"
    default_seed = 5001
    start = datetime(2026, 7, 8, 19, 0, tzinfo=timezone.utc)
    onset_minute = 42

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="consumer_crash_loop_logs", source=S.LOGS, service=QUEUE, role=R.ROOT_CAUSE,
                           description=f"fulfilment-worker consumers crash on message {POISON_ID} (KeyError: 'sku'); "
                                       f"it is requeued and redelivered hundreds of times, no dead-letter queue."),
            EvidenceSignal(key="queue_consumption_collapse", source=S.METRICS, service=QUEUE, role=R.ROOT_CAUSE,
                           description="order-queue consume_rate drops from ~80 to ~4 msg/s at 19:42 while "
                                       "publish_rate is unchanged; queue_depth and consumer lag climb steadily.",
                           record_ids=[metric_id(QUEUE, "consume_rate"), metric_id(QUEUE, "queue_depth"),
                                       metric_id(QUEUE, "consumer_lag_seconds")]),
            EvidenceSignal(key="queue_full_logs", source=S.LOGS, service=QUEUE, role=R.ROOT_CAUSE,
                           description=f"order-queue reaches max-length {MAX_LENGTH} at 20:04 and starts rejecting "
                                       f"publishes."),
            EvidenceSignal(key="poison_message_origin", source=S.LOGS, service=ORDER, role=R.SUPPORTING,
                           description=f"order-service created {POISON_ORDER} with items=0 (gift-card-only) at 19:42, "
                                       f"just before consumers started failing."),
            EvidenceSignal(key="trace_publish_rejected", source=S.TRACES, service=ORDER, role=R.SUPPORTING,
                           description="From 20:04 checkout traces fail at order-service 'publish order.created' "
                                       "with QueueFull."),
            EvidenceSignal(key="order_queue_dependency", source=S.DEPENDENCIES, service=ORDER, role=R.SUPPORTING,
                           description="order-service publishes order.created events to order-queue.",
                           record_ids=[f"{ORDER}->{QUEUE}"]),
            EvidenceSignal(key="publish_rejected_logs", source=S.LOGS, service=ORDER, role=R.SYMPTOM,
                           description="order-service rolls back orders because the publish was rejected."),
            EvidenceSignal(key="checkout_failure_rate", source=S.METRICS, service=ORDER, role=R.SYMPTOM,
                           description="order-service error rate ~95% and api-gateway errors up from 20:04.",
                           record_ids=[metric_id(ORDER, "error_rate"), metric_id(API_GATEWAY, "error_rate")]),
            EvidenceSignal(key="payment_deploy", source=S.DEPLOYMENTS, service=PAYMENT, role=R.DISTRACTOR,
                           description="payment-service v5.2.1 deployed 4 minutes before consumers started failing; "
                                       "payment metrics stay normal.",
                           record_ids=[PAYMENT_DEPLOY.id]),
            EvidenceSignal(key="auth_latency_blip", source=S.LOGS, service=AUTH, role=R.DISTRACTOR,
                           description="auth-service latency blip at 19:25-19:29 (slow JWKS endpoint), recovered.",
                           record_ids=[metric_id(AUTH, "latency_p99_ms")]),
            EvidenceSignal(key="postgres_checkpoint_spike", source=S.LOGS, service=DATABASE, role=R.DISTRACTOR,
                           description="Checkpoint I/O spike at 19:55-19:58; query latency barely moves.",
                           record_ids=[metric_id(DATABASE, "disk_io_utilization")]),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [PAYMENT_DEPLOY]

    # ------------------------------------------------------------------ #
    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        on, full = self.onset_minute, FULL_MINUTE
        if service == QUEUE and minute >= on:
            if metric == "consume_rate":
                return rng.gauss(4, 1.2)
            if metric == "queue_depth":
                if minute < full:
                    return ramp(minute, on, full, 40, MAX_LENGTH) + rng.gauss(0, 150)
                return MAX_LENGTH
            if metric == "consumer_lag_seconds":
                return (minute - on) * 60 + rng.uniform(0, 30)
            if metric == "publish_rate" and minute >= full:
                return rng.uniform(0, 1.5)  # rejected publishes are not counted
        if minute >= full:
            if service == ORDER and metric == "error_rate":
                return rng.gauss(95, 1.5)
            if service == API_GATEWAY and metric == "error_rate":
                return rng.gauss(17, 1.2)
            if service == PAYMENT and metric == "request_rate":
                return value  # payments still happen before the publish step
        if service == AUTH and metric == "latency_p99_ms" and AUTH_BLIP_START <= minute <= AUTH_BLIP_END:
            return rng.gauss(190, 20)
        if service == AUTH and metric == "latency_p50_ms" and AUTH_BLIP_START <= minute <= AUTH_BLIP_END:
            return rng.gauss(40, 5)
        if service == DATABASE and CHECKPOINT_START <= minute <= CHECKPOINT_END:
            if metric == "disk_io_utilization":
                return rng.gauss(71, 4)
            if metric == "query_latency_p99_ms":
                return value + 6
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if kind != CHECKOUT or minute < FULL_MINUTE:
            return None
        publish = plan.find(QUEUE, "publish order.created")
        create = plan.find(ORDER, "CreateOrder")
        assert publish is not None and create is not None
        publish.attributes["error.type"] = "QueueFull"
        publish.attributes["messaging.destination"] = "order.created"
        fail(plan, publish, http_status=503)
        create.attributes["http.status_code"] = 503
        order_id = f"ord-{rng.randint(60000, 69999)}"
        create.logs.append(PlannedLog(ORDER, LogLevel.ERROR, _rejected_message(order_id),
                                      attributes={"order_id": order_id, "queue": QUEUE},
                                      signal_key="publish_rejected_logs"))
        return "trace_publish_rejected"

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        logs.append(PlannedLog(ORDER, LogLevel.INFO,
                               f"Order created order_id={POISON_ORDER} items=0 total_cents=2500 type=gift_card_only",
                               minute=on - 0.15, attributes={"order_id": POISON_ORDER},
                               signal_key="poison_message_origin"))
        logs.append(PlannedLog(ORDER, LogLevel.INFO,
                               f"Published order.created to order-queue message_id={POISON_ID}",
                               minute=on - 0.14, attributes={"message_id": POISON_ID},
                               signal_key="poison_message_origin"))

        # Crash loop: every redelivery kills a consumer.
        m, delivery = on + 0.05, 1
        while m < end:
            worker = WORKERS[delivery % len(WORKERS)]
            logs.append(PlannedLog(QUEUE, LogLevel.ERROR,
                                   f"Consumer {worker} channel closed: unhandled exception processing message "
                                   f"{POISON_ID} (KeyError: 'sku'); message requeued delivery_count={delivery}",
                                   minute=m, attributes={"consumer": worker, "message_id": POISON_ID},
                                   signal_key="consumer_crash_loop_logs"))
            if delivery % 4 == 1:
                logs.append(PlannedLog(QUEUE, LogLevel.WARN,
                                       f"Message {POISON_ID} redelivered delivery_count={delivery}; "
                                       f"no dead-letter exchange configured for order.created",
                                       minute=m + 0.01, attributes={"message_id": POISON_ID},
                                       signal_key="consumer_crash_loop_logs"))
            m += rng.uniform(0.25, 0.6)
            delivery += 1

        m = on + 5
        while m < FULL_MINUTE:
            depth = int(ramp(m, on, FULL_MINUTE, 40, MAX_LENGTH))
            logs.append(PlannedLog(QUEUE, LogLevel.WARN,
                                   f"Queue order.created depth={depth} exceeds alert threshold 10000 "
                                   f"(consumers=3, consume_rate~4/s)",
                                   minute=m + rng.random() * 0.3, signal_key="queue_consumption_collapse"))
            m += 5

        logs.append(PlannedLog(QUEUE, LogLevel.ERROR,
                               f"Queue order.created reached max-length {MAX_LENGTH}; rejecting publishes "
                               f"(overflow=reject-publish)",
                               minute=FULL_MINUTE + 0.02, signal_key="queue_full_logs"))
        for minute in range(FULL_MINUTE, end):
            n = rng.randint(30, 60)
            logs.append(PlannedLog(QUEUE, LogLevel.WARN,
                                   f"Rejected {n} publishes to order.created in the last minute (queue full)",
                                   minute=minute + 0.99, signal_key="queue_full_logs"))
            for _ in range(rng.randint(4, 8)):
                order_id = f"ord-{rng.randint(60000, 69999)}"
                logs.append(PlannedLog(ORDER, LogLevel.ERROR, _rejected_message(order_id),
                                       minute=minute + rng.random(), attributes={"order_id": order_id, "queue": QUEUE},
                                       signal_key="publish_rejected_logs"))

        # Distractor: payment rollout.
        d = PAYMENT_DEPLOY
        logs.append(PlannedLog(PAYMENT, LogLevel.INFO, f"Starting payment-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.05))
        logs.append(PlannedLog(PAYMENT, LogLevel.WARN, "Log field 'req_id' is deprecated; use 'request_id'",
                               minute=d.minute + 0.2, signal_key="payment_deploy"))

        # Distractor: auth JWKS slowness.
        for i, m in enumerate([25.2, 26.5, 27.9]):
            logs.append(PlannedLog(AUTH, LogLevel.WARN,
                                   f"JWKS fetch from identity provider slow duration_ms={[1800, 2400, 1500][i]}",
                                   minute=m, signal_key="auth_latency_blip"))
        logs.append(PlannedLog(AUTH, LogLevel.INFO, "JWKS cache refreshed keys=3", minute=AUTH_BLIP_END + 0.4,
                               signal_key="auth_latency_blip"))

        # Distractor: checkpoint spike.
        logs.append(PlannedLog(DATABASE, LogLevel.WARN,
                               "checkpoints are occurring too frequently (18 seconds apart)",
                               minute=CHECKPOINT_START + 0.4, signal_key="postgres_checkpoint_spike"))
        logs.append(PlannedLog(DATABASE, LogLevel.INFO, "checkpoint complete: wrote 18842 buffers (11.5%)",
                               minute=CHECKPOINT_END + 0.3, signal_key="postgres_checkpoint_spike"))
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0708-01",
            title="Checkout failing with 503 and orders not fulfilled",
            description=("Almost every checkout now fails with HTTP 503 from order-service. Support also reports "
                         "that orders placed in the last half hour have not been picked for fulfilment."),
            severity=Severity.SEV1,
            affected_service=ORDER,
            detected_at=self.at(FULL_MINUTE + 3),
            symptoms=["order-service error_rate ~95%", "no fulfilment confirmations since ~19:40",
                      "api-gateway 5xx elevated"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("Checkout is failing with HTTP 503 from order-service and recent orders are not being "
                             "fulfilled. Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="queue_backlog",
                service=QUEUE,
                component=f"order-queue order.created consumers (fulfilment-worker) stuck on poison message {POISON_ID}",
                summary=(f"A gift-card-only order ({POISON_ORDER}, items=0) produced an order.created message that "
                         f"crashes every fulfilment-worker consumer. Without a dead-letter queue the broker requeues "
                         f"it forever, consumption collapses to ~4 msg/s, and the queue fills to its {MAX_LENGTH} "
                         f"max-length at 20:04. The broker then rejects publishes and order-service fails checkouts "
                         f"with 503."),
            ),
            contributing_factors=[
                "No dead-letter exchange or max delivery count on order.created.",
                "fulfilment-worker does not handle orders without line items.",
                "Queue depth alerting did not page before the queue was full.",
            ],
            required_evidence=["consumer_crash_loop_logs", "queue_consumption_collapse", "queue_full_logs"],
            supporting_evidence=["poison_message_origin", "trace_publish_rejected", "order_queue_dependency",
                                 "publish_rejected_logs", "checkout_failure_rate"],
            distractors=["payment_deploy", "auth_latency_blip", "postgres_checkpoint_spike"],
            incorrect_conclusions=[
                IncorrectConclusion(category="deployment_regression", service=PAYMENT,
                                    why_wrong="payment-service metrics are normal after its deploy and payment is not "
                                              "where checkouts fail."),
                IncorrectConclusion(category="application_bug", service=ORDER,
                                    why_wrong="order-service only fails because order-queue rejects its publishes."),
                IncorrectConclusion(category="traffic_spike", service=QUEUE,
                                    why_wrong="publish_rate is flat until the queue is full; consumption collapsed."),
                IncorrectConclusion(category="database_server_overload", service=DATABASE,
                                    why_wrong="The checkpoint spike was brief and query latency stayed normal."),
            ],
            recommended_actions=[
                f"Move message {POISON_ID} to a parking queue so consumers can drain the backlog "
                "(requires human approval).",
                "Add a dead-letter exchange and a max delivery count to order.created.",
                "Fix fulfilment-worker to handle orders without line items.",
                "Monitor queue_depth and consume_rate until the backlog is drained.",
            ],
        )
