"""Scenario: network packet loss between one availability zone and payment-service.

Story
-----
At 02:46 a top-of-rack switch in us-east-1b starts dropping packets. order-service
runs half its pods in us-east-1b; their TCP connections to payment-service time
out (1000ms connect timeout, one retry). Requests from those pods usually fail
after ~2s, sometimes succeed on the retry. Pods in us-east-1a are unaffected.

payment-service itself is healthy: the failing requests never reach it, so its
error rate and latency stay flat and only its request rate drops. order-service
logs connect timeouts that all come from zone-b pods, and node-level TCP
retransmission warnings appear for us-east-1b only.

Distractors
-----------
* payment-service v5.3.0 deployed at 02:34, 12 minutes before onset (new charges
  API client) with a deprecation warning in its logs. The obvious suspect.
* api-gateway reloaded its TLS certificate at 02:44.
* inventory-service logs a steady trickle of 404s for a delisted SKU.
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
    SpanStatus,
)
from simulator.services.catalog import API_GATEWAY, INVENTORY, ORDER, PAYMENT, QUEUE
from simulator.traces import CHECKOUT, PlannedLog, SpanPlan, fail

ZONE_A, ZONE_B = "us-east-1a", "us-east-1b"
PODS = {ZONE_A: ["order-service-6f8d2-a1", "order-service-6f8d2-a2"],
        ZONE_B: ["order-service-6f8d2-b1", "order-service-6f8d2-b2"]}
PAYMENT_ADDR = "10.42.17.23:8443"
CONNECT_TIMEOUT_MS = 1000
P_BOTH_FAIL, P_RETRY_OK = 0.55, 0.30  # for requests from zone-b pods after onset
FAILURE_RATE = 0.5 * P_BOTH_FAIL  # half the order-service pods are in zone b
CERT_RELOAD = 44.0

PAYMENT_DEPLOY = PlannedDeployment(PAYMENT, "5.3.0", 34.0, "m.rahman", "a07f3d2",
                                   "Migrate to charges API client v2")


def _connect_log(pod: str, attempt: int) -> str:
    return (f"Charge request to payment-service failed: connect timeout after {CONNECT_TIMEOUT_MS}ms "
            f"(attempt {attempt}/2) pod={pod} zone={ZONE_B} dst={PAYMENT_ADDR}")


class NetworkFailure(Scenario):
    scenario_id = "network_failure_001"
    incident_type = "network_failure"
    difficulty = "hard"
    default_seed = 6001
    start = datetime(2026, 8, 19, 2, 0, tzinfo=timezone.utc)
    onset_minute = 46

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="connect_timeout_logs", source=S.LOGS, service=ORDER, role=R.ROOT_CAUSE,
                           description=f"order-service connect timeouts to payment-service ({PAYMENT_ADDR}), all "
                                       f"from {ZONE_B} pods."),
            EvidenceSignal(key="trace_connect_timeout", source=S.TRACES, service=ORDER, role=R.ROOT_CAUSE,
                           description="Failing checkout traces end in order-service http.connect payment-service "
                                       "spans (ConnectTimeout) on zone-b pods; no payment-service span exists."),
            EvidenceSignal(key="zone_b_retransmits", source=S.LOGS, service=ORDER, role=R.ROOT_CAUSE,
                           description=f"Node TCP retransmission / packet loss warnings for {ZONE_B} only."),
            EvidenceSignal(key="payment_traffic_drop_healthy", source=S.METRICS, service=PAYMENT, role=R.SUPPORTING,
                           description="payment-service request rate drops ~27% while its error rate and latency stay "
                                       "flat: failing requests never arrive.",
                           record_ids=[metric_id(PAYMENT, "request_rate"), metric_id(PAYMENT, "error_rate"),
                                       metric_id(PAYMENT, "latency_p99_ms")]),
            EvidenceSignal(key="order_payment_dependency", source=S.DEPENDENCIES, service=ORDER, role=R.SUPPORTING,
                           description="order-service calls payment-service synchronously during checkout.",
                           record_ids=[f"{ORDER}->{PAYMENT}"]),
            EvidenceSignal(key="order_errors_latency", source=S.METRICS, service=ORDER, role=R.SYMPTOM,
                           description="order-service error rate ~27% and p99 latency ~2.1s from 02:46.",
                           record_ids=[metric_id(ORDER, "error_rate"), metric_id(ORDER, "latency_p99_ms"),
                                       metric_id(API_GATEWAY, "error_rate")]),
            EvidenceSignal(key="checkout_502_logs", source=S.LOGS, service=ORDER, role=R.SYMPTOM,
                           description="CreateOrder returning 502 because payment-service was unreachable."),
            EvidenceSignal(key="payment_deploy", source=S.DEPLOYMENTS, service=PAYMENT, role=R.DISTRACTOR,
                           description="payment-service v5.3.0 deployed 12 minutes before onset; payment-service "
                                       "errors and latency stay flat afterwards.",
                           record_ids=[PAYMENT_DEPLOY.id]),
            EvidenceSignal(key="payment_config_warning", source=S.LOGS, service=PAYMENT, role=R.DISTRACTOR,
                           description="Deprecated config key warning logged by the new payment-service version."),
            EvidenceSignal(key="gateway_cert_reload", source=S.LOGS, service=API_GATEWAY, role=R.DISTRACTOR,
                           description="api-gateway TLS certificate reload at 02:44, two minutes before onset."),
            EvidenceSignal(key="inventory_sku_404s", source=S.LOGS, service=INVENTORY, role=R.DISTRACTOR,
                           description="Steady 404s for a delisted SKU across the whole window."),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [PAYMENT_DEPLOY]

    # ------------------------------------------------------------------ #
    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        if minute < self.onset_minute:
            return value
        if service == ORDER:
            if metric == "error_rate":
                return rng.gauss(FAILURE_RATE * 100, 2)
            if metric == "latency_p99_ms":
                return rng.gauss(2 * CONNECT_TIMEOUT_MS + 120, 40)
            if metric == "latency_p50_ms":
                return value * 1.3
        if service == PAYMENT and metric == "request_rate":
            return value * (1 - FAILURE_RATE)
        if service == API_GATEWAY and metric == "error_rate":
            return rng.gauss(5.6, 0.6)
        if service == API_GATEWAY and metric == "latency_p99_ms":
            return rng.gauss(2 * CONNECT_TIMEOUT_MS + 200, 50)
        if service == QUEUE and metric in ("publish_rate", "consume_rate"):
            return value * (1 - FAILURE_RATE)
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if kind != CHECKOUT:
            return None
        create = plan.find(ORDER, "CreateOrder")
        charge = plan.find(PAYMENT, "ChargePayment")
        assert create is not None and charge is not None
        zone = rng.choice([ZONE_A, ZONE_B])
        pod = rng.choice(PODS[zone])
        for span in create.walk():
            if span.service == ORDER:
                span.attributes["k8s.pod.name"] = pod
                span.attributes["cloud.availability_zone"] = zone
        if zone != ZONE_B or minute < self.onset_minute:
            return None
        roll = rng.random()
        if roll >= P_BOTH_FAIL + P_RETRY_OK:
            return None  # this connection got through
        attrs = {"net.peer.name": PAYMENT, "net.peer.addr": PAYMENT_ADDR, "k8s.pod.name": pod,
                 "cloud.availability_zone": zone, "error.type": "ConnectTimeout"}
        first = SpanPlan(ORDER, "http.connect payment-service", CONNECT_TIMEOUT_MS + rng.uniform(0, 3),
                         attributes=dict(attrs))
        first.logs.append(PlannedLog(ORDER, LogLevel.WARN, _connect_log(pod, 1), attributes={"pod": pod, "zone": zone},
                                     signal_key="connect_timeout_logs"))
        idx = create.children.index(charge)
        if roll < P_BOTH_FAIL:
            second = SpanPlan(ORDER, "http.connect payment-service", CONNECT_TIMEOUT_MS + rng.uniform(0, 3),
                              attributes=dict(attrs))
            second.logs.append(PlannedLog(ORDER, LogLevel.ERROR, _connect_log(pod, 2),
                                          attributes={"pod": pod, "zone": zone}, signal_key="connect_timeout_logs"))
            create.children[idx:idx + 1] = [first, second]
            fail(plan, second, http_status=502)
            first.status = SpanStatus.ERROR
            create.attributes["http.status_code"] = 502
            create.logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                          "CreateOrder failed: payment-service unreachable, returning 502",
                                          attributes={"pod": pod, "upstream": PAYMENT}, signal_key="checkout_502_logs"))
        else:
            # The first attempt timed out but the retry got through. The span stays OK (the caller recovered,
            # and errors must propagate to callers) and records the timeout in its attributes.
            first.attributes["retry.succeeded"] = True
            create.children.insert(idx, first)
        return "trace_connect_timeout"

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        # Unsampled traffic: connect timeouts from zone-b pods only.
        for minute in range(on, end):
            for _ in range(rng.randint(3, 6)):
                pod = rng.choice(PODS[ZONE_B])
                t = minute + rng.random()
                logs.append(PlannedLog(ORDER, LogLevel.WARN, _connect_log(pod, 1), minute=t,
                                       attributes={"pod": pod, "zone": ZONE_B}, signal_key="connect_timeout_logs"))
                if rng.random() < P_BOTH_FAIL / (P_BOTH_FAIL + P_RETRY_OK):
                    logs.append(PlannedLog(ORDER, LogLevel.ERROR, _connect_log(pod, 2), minute=t + 0.017,
                                           attributes={"pod": pod, "zone": ZONE_B},
                                           signal_key="connect_timeout_logs"))
                    logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                           "CreateOrder failed: payment-service unreachable, returning 502",
                                           minute=t + 0.018, attributes={"pod": pod, "upstream": PAYMENT},
                                           signal_key="checkout_502_logs"))
            for pod in PODS[ZONE_B]:
                rate = round(rng.uniform(6.5, 11.0), 1)
                logs.append(PlannedLog(ORDER, LogLevel.WARN,
                                       f"node-agent: tcp retransmission rate {rate}% on eth0 (pod={pod} "
                                       f"zone={ZONE_B} node=ip-10-42-33-{PODS[ZONE_B].index(pod) + 11})",
                                       minute=minute + rng.random(), attributes={"pod": pod, "zone": ZONE_B},
                                       signal_key="zone_b_retransmits"))

        # Distractor: payment deploy and its noisy-but-harmless config warning.
        d = PAYMENT_DEPLOY
        logs.append(PlannedLog(PAYMENT, LogLevel.INFO, f"Starting payment-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.05))
        m = d.minute + 0.3
        while m < end:
            logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                   "Config key 'charges.legacy_client' is deprecated and ignored; using client v2",
                                   minute=m, signal_key="payment_config_warning"))
            m += rng.uniform(8, 14)

        # Distractor: TLS certificate reload on the gateway.
        logs.append(PlannedLog(API_GATEWAY, LogLevel.INFO,
                               "Reloaded TLS certificate for api.shop.example (expires 2027-02-16); 0 connections dropped",
                               minute=CERT_RELOAD, signal_key="gateway_cert_reload"))
        logs.append(PlannedLog(API_GATEWAY, LogLevel.WARN, "TLS session cache flushed after certificate reload",
                               minute=CERT_RELOAD + 0.02, signal_key="gateway_cert_reload"))

        # Distractor: delisted SKU 404s, all window long.
        m = rng.uniform(0, 3)
        while m < end:
            logs.append(PlannedLog(INVENTORY, LogLevel.WARN, "Stock lookup failed sku=SKU-0999 status=404 (delisted)",
                                   minute=m, signal_key="inventory_sku_404s"))
            m += rng.uniform(2, 6)
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0819-01",
            title="Checkout errors: order-service returning 502",
            description=("About a quarter of checkouts fail with HTTP 502 from order-service and the rest are "
                         "slower than usual. payment-service was deployed shortly before the errors started."),
            severity=Severity.SEV2,
            affected_service=ORDER,
            detected_at=self.at(self.onset_minute + 6),
            symptoms=["order-service error_rate ~27%", "checkout p99 latency ~2s",
                      "errors mention payment-service"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("About a quarter of checkouts fail with HTTP 502 from order-service. payment-service was "
                             "deployed shortly before. Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="network_failure",
                service=ORDER,
                component=f"network path from {ZONE_B} (order-service zone-b pods) to payment-service",
                summary=(f"Packet loss in availability zone {ZONE_B} from 02:46 makes TCP connects from the "
                         f"order-service pods in that zone to payment-service time out ({CONNECT_TIMEOUT_MS}ms, one "
                         f"retry). Requests from zone-b pods fail with 502 or are ~1-2s slower; zone-a pods are "
                         f"fine. payment-service never receives the failing requests and is healthy, so its 02:34 "
                         f"deploy is not the cause."),
            ),
            contributing_factors=[
                "order-service does not avoid unhealthy zones (no zone-aware load balancing or outlier ejection).",
                "No network-level alert on TCP retransmission rate per zone.",
            ],
            required_evidence=["connect_timeout_logs", "trace_connect_timeout", "zone_b_retransmits"],
            supporting_evidence=["payment_traffic_drop_healthy", "order_payment_dependency", "order_errors_latency",
                                 "checkout_502_logs"],
            distractors=["payment_deploy", "payment_config_warning", "gateway_cert_reload", "inventory_sku_404s"],
            incorrect_conclusions=[
                IncorrectConclusion(category="deployment_regression", service=PAYMENT,
                                    why_wrong="payment-service error rate and latency are flat after the deploy; the "
                                              "failing requests never reach it."),
                IncorrectConclusion(category="certificate_error", service=API_GATEWAY,
                                    why_wrong="The reload dropped no connections and failures are between "
                                              "order-service and payment-service."),
                IncorrectConclusion(category="application_bug", service=ORDER,
                                    why_wrong="Failures are limited to zone-b pods and are TCP connect timeouts, not "
                                              "a code path; zone-a pods run the same version without errors."),
            ],
            recommended_actions=[
                f"Drain or cordon order-service pods in {ZONE_B} and shift traffic to {ZONE_A} "
                "(requires human approval).",
                f"Escalate the {ZONE_B} packet loss to the network/cloud provider team.",
                "Add zone-aware routing and outlier ejection for order-service -> payment-service calls.",
                "Do not roll back payment-service: it is healthy.",
            ],
        )
