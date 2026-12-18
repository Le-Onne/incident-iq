"""Scenario: external payment provider latency (slow downstream dependency).

Story
-----
payment-service authorises every charge with the external provider
``stripe-sim`` before writing it to the database. From 15:47 the provider's
API slows down sharply: calls that took ~30ms now take 1.2-6s. payment-service
gives up after a 5000ms client timeout and returns HTTP 502, so about a fifth of
checkouts fail and the rest are seconds slower.

Nothing inside the platform changed: payment-service CPU, request rate, its DB
pool and postgres-primary are all normal while the time is spent waiting on the
provider (visible as a ``provider.authorize`` span with a large self time).

Distractors
-----------
* auth-service v4.2.1 deployed 7 minutes before onset (JWKS key rotation); auth
  latency and errors stay flat.
* A long-running analytics query raises postgres-primary CPU and disk I/O at
  15:52-15:56, *after* the errors began, and payment DB spans stay fast.
* api-gateway rate-limits a partner feed at 15:20-15:30 (a different client,
  long before onset).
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

PROVIDER = "stripe-sim"
PROVIDER_URL = "https://api.stripe-sim.example/v1/payment_intents"
TIMEOUT_MS = 5000
SLOW_MIN_MS, SLOW_MAX_MS = 1200, 6000
FAILURE_RATE = (SLOW_MAX_MS - TIMEOUT_MS) / (SLOW_MAX_MS - SLOW_MIN_MS)  # ~0.21
QUERY_START, QUERY_END = 52, 56
RATE_LIMIT_START, RATE_LIMIT_END = 20, 30

AUTH_DEPLOY = PlannedDeployment(AUTH, "4.2.1", 40.0, "k.nguyen", "b7e0c55", "Rotate JWKS signing key set")


def _timeout_message(charge_id: str) -> str:
    return (f"Payment provider {PROVIDER} timed out after {TIMEOUT_MS}ms "
            f"(POST /v1/payment_intents) charge_id={charge_id}")


class DownstreamLatency(Scenario):
    scenario_id = "downstream_latency_001"
    incident_type = "downstream_dependency_latency"
    difficulty = "medium"
    default_seed = 3001
    start = datetime(2026, 5, 14, 15, 0, tzinfo=timezone.utc)
    onset_minute = 47

    # ------------------------------------------------------------------ #
    def signals(self) -> list[EvidenceSignal]:
        S, R = EvidenceSource, EvidenceRole
        return [
            EvidenceSignal(key="trace_provider_latency", source=S.TRACES, service=PAYMENT, role=R.ROOT_CAUSE,
                           description=f"Checkout traces spend 1.2-5s in payment-service provider.authorize calls to "
                                       f"{PROVIDER}; failing ones time out at {TIMEOUT_MS}ms."),
            EvidenceSignal(key="provider_timeout_logs", source=S.LOGS, service=PAYMENT, role=R.ROOT_CAUSE,
                           description=f"'Payment provider {PROVIDER} timed out' errors and slow-response warnings "
                                       f"from 15:47."),
            EvidenceSignal(key="payment_latency_jump", source=S.METRICS, service=PAYMENT, role=R.ROOT_CAUSE,
                           description="payment-service p50 latency ~55ms -> ~900ms and p99 -> ~5s at 15:47 with "
                                       "flat request rate and CPU.",
                           record_ids=[metric_id(PAYMENT, "latency_p50_ms"), metric_id(PAYMENT, "latency_p99_ms")]),
            EvidenceSignal(key="provider_circuit_breaker_logs", source=S.LOGS, service=PAYMENT, role=R.SUPPORTING,
                           description=f"Circuit breaker for {PROVIDER} reports rising failure ratio but stays closed."),
            EvidenceSignal(key="payment_internals_healthy", source=S.METRICS, service=PAYMENT, role=R.SUPPORTING,
                           description="payments-pool usage, pool wait and CPU are normal: time is spent outside the "
                                       "service, not on the database.",
                           record_ids=[metric_id(PAYMENT, "db_pool_in_use"), metric_id(PAYMENT, "db_pool_wait_ms"),
                                       metric_id(PAYMENT, "cpu_utilization")]),
            EvidenceSignal(key="order_payment_dependency", source=S.DEPENDENCIES, service=ORDER, role=R.SUPPORTING,
                           description="order-service calls payment-service synchronously during checkout.",
                           record_ids=[f"{ORDER}->{PAYMENT}"]),
            EvidenceSignal(key="checkout_latency_errors", source=S.METRICS, service=ORDER, role=R.SYMPTOM,
                           description="order-service and api-gateway p99 latency ~5s and error rates up from 15:47.",
                           record_ids=[metric_id(ORDER, "latency_p99_ms"), metric_id(ORDER, "error_rate"),
                                       metric_id(API_GATEWAY, "latency_p99_ms"), metric_id(PAYMENT, "error_rate")]),
            EvidenceSignal(key="order_payment_errors", source=S.LOGS, service=ORDER, role=R.SYMPTOM,
                           description="order-service CreateOrder failures citing payment-service 502s."),
            EvidenceSignal(key="auth_deploy", source=S.DEPLOYMENTS, service=AUTH, role=R.DISTRACTOR,
                           description="auth-service v4.2.1 (JWKS key rotation) 7 minutes before onset; auth stays "
                                       "healthy and is not on the slow path.",
                           record_ids=[AUTH_DEPLOY.id]),
            EvidenceSignal(key="postgres_analytics_query", source=S.LOGS, service=DATABASE, role=R.DISTRACTOR,
                           description="Long analytics query 15:52-15:56 raised DB CPU and disk I/O, after errors had "
                                       "already started; DB spans stay fast.",
                           record_ids=[metric_id(DATABASE, "cpu_utilization")]),
            EvidenceSignal(key="partner_rate_limit", source=S.LOGS, service=API_GATEWAY, role=R.DISTRACTOR,
                           description="api-gateway rate-limited a partner feed at 15:20-15:30, unrelated client."),
        ]

    def deployments(self) -> list[PlannedDeployment]:
        return [AUTH_DEPLOY]

    # ------------------------------------------------------------------ #
    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        on = self.onset_minute
        after = minute >= on
        if service == PAYMENT and after:
            if metric == "latency_p50_ms":
                return ramp(minute, on, on + 2, 400, 900) + rng.gauss(0, 60)
            if metric == "latency_p99_ms":
                return rng.gauss(TIMEOUT_MS - 60, 40)
            if metric == "error_rate":
                return ramp(minute, on, on + 2, 8, FAILURE_RATE * 100) + rng.gauss(0, 2)
        if service == ORDER and after:
            if metric == "latency_p50_ms":
                return ramp(minute, on, on + 2, 450, 980) + rng.gauss(0, 60)
            if metric == "latency_p99_ms":
                return rng.gauss(TIMEOUT_MS + 80, 50)
            if metric == "error_rate":
                return ramp(minute, on, on + 2, 8, FAILURE_RATE * 100) + rng.gauss(0, 2)
        if service == API_GATEWAY and after:
            if metric == "latency_p99_ms":
                return rng.gauss(TIMEOUT_MS + 150, 60)
            if metric == "latency_p50_ms":
                return value * 1.4
            if metric == "error_rate":
                return rng.gauss(4.2, 0.5)
        if service == QUEUE and metric in ("publish_rate", "consume_rate") and after:
            return value * (1 - FAILURE_RATE)
        if service == DATABASE and QUERY_START <= minute <= QUERY_END:
            if metric == "cpu_utilization":
                return rng.gauss(66, 3)
            if metric == "disk_io_utilization":
                return rng.gauss(58, 4)
        return value

    # ------------------------------------------------------------------ #
    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        if kind != CHECKOUT:
            return None
        charge = plan.find(PAYMENT, "ChargePayment")
        create = plan.find(ORDER, "CreateOrder")
        assert charge is not None and create is not None
        provider = SpanPlan(PAYMENT, "provider.authorize", rng.gauss(32, 6),
                            attributes={"peer.service": PROVIDER, "http.method": "POST", "http.url": PROVIDER_URL,
                                        "http.status_code": 200})
        charge.self_ms = max(2.0, charge.self_ms - 30)  # time previously attributed to the provider call
        charge.children.insert(0, provider)
        if minute < self.onset_minute:
            return None
        delay = rng.uniform(SLOW_MIN_MS, SLOW_MAX_MS)
        charge_id = f"ch_{rng.getrandbits(40):010x}"
        if delay >= TIMEOUT_MS:
            provider.self_ms = TIMEOUT_MS + rng.uniform(0, 4)
            provider.attributes["error.type"] = "ProviderTimeout"
            fail(plan, provider, http_status=504)
            charge.attributes["http.status_code"] = 502
            provider.logs.append(PlannedLog(PAYMENT, LogLevel.ERROR, _timeout_message(charge_id),
                                            attributes={"provider": PROVIDER, "timeout_ms": TIMEOUT_MS},
                                            signal_key="provider_timeout_logs"))
            create.logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                          "CreateOrder failed: payment-service POST /v1/charges returned 502",
                                          attributes={"upstream": PAYMENT}, signal_key="order_payment_errors"))
        else:
            provider.self_ms = delay
            if delay > 2500:
                provider.logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                                f"Slow response from payment provider {PROVIDER} "
                                                f"duration_ms={int(delay)} charge_id={charge_id}",
                                                attributes={"provider": PROVIDER},
                                                signal_key="provider_timeout_logs"))
        return "trace_provider_latency"

    # ------------------------------------------------------------------ #
    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs: list[PlannedLog] = []
        on, end = self.onset_minute, self.duration_minutes

        # Unsampled traffic: more timeouts, slow responses and downstream errors.
        for minute in range(on, end):
            for _ in range(rng.randint(3, 7)):
                t = minute + rng.random()
                logs.append(PlannedLog(PAYMENT, LogLevel.ERROR, _timeout_message(f"ch_{rng.getrandbits(40):010x}"),
                                       minute=t, attributes={"provider": PROVIDER, "timeout_ms": TIMEOUT_MS},
                                       signal_key="provider_timeout_logs"))
                logs.append(PlannedLog(ORDER, LogLevel.ERROR,
                                       "CreateOrder failed: payment-service POST /v1/charges returned 502",
                                       minute=t + 0.001, attributes={"upstream": PAYMENT},
                                       signal_key="order_payment_errors"))
            for _ in range(rng.randint(2, 5)):
                logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                       f"Slow response from payment provider {PROVIDER} "
                                       f"duration_ms={rng.randint(2500, 4990)} charge_id=ch_{rng.getrandbits(40):010x}",
                                       minute=minute + rng.random(), attributes={"provider": PROVIDER},
                                       signal_key="provider_timeout_logs"))
        for i, m in enumerate(range(on + 1, end, 5)):
            ratio = round(FAILURE_RATE + rng.uniform(-0.03, 0.03), 2)
            logs.append(PlannedLog(PAYMENT, LogLevel.WARN,
                                   f"Circuit breaker '{PROVIDER}' failure_ratio={ratio} below trip threshold 0.50; "
                                   f"state=closed slow_call_ratio={round(0.9 + rng.uniform(-0.05, 0.05), 2)}",
                                   minute=m + rng.random(), attributes={"provider": PROVIDER},
                                   signal_key="provider_circuit_breaker_logs"))

        # Distractor: auth rollout.
        d = AUTH_DEPLOY
        logs.append(PlannedLog(AUTH, LogLevel.INFO, f"Starting auth-service v{d.version} (commit {d.commit_sha})",
                               minute=d.minute + 0.05, signal_key="auth_deploy"))
        logs.append(PlannedLog(AUTH, LogLevel.INFO, "JWKS cache refreshed keys=4 (rotated kid=2026-05)",
                               minute=d.minute + 0.4))

        # Distractor: analytics query on the database.
        logs.append(PlannedLog(DATABASE, LogLevel.WARN,
                               "temporary file: path \"base/pgsql_tmp/pgsql_tmp4412.3\", size 1073741824 "
                               "(user=analytics_ro, query on reporting.daily_sales)",
                               minute=QUERY_START + 0.3, signal_key="postgres_analytics_query"))
        logs.append(PlannedLog(DATABASE, LogLevel.WARN,
                               "duration: 241833.112 ms  statement: SELECT date_trunc('day', created_at), sum(total) "
                               "FROM reporting.daily_sales GROUP BY 1 (user=analytics_ro)",
                               minute=QUERY_END + 0.1, signal_key="postgres_analytics_query"))

        # Distractor: partner feed rate limiting, long before onset.
        m = RATE_LIMIT_START + rng.random()
        while m < RATE_LIMIT_END:
            logs.append(PlannedLog(API_GATEWAY, LogLevel.WARN,
                                   "Rate limit exceeded client=partner-feed-7 path=/api/products limit=50/s",
                                   minute=m, signal_key="partner_rate_limit"))
            m += rng.uniform(0.8, 2.0)
        return logs

    # ------------------------------------------------------------------ #
    def incident_report(self) -> IncidentReport:
        return IncidentReport(
            id="INC-2026-0514-01",
            title="Slow and failing checkouts",
            description=("Checkout has become very slow and some customers see payment errors. api-gateway p99 "
                         "latency on /api/checkout is above 5 seconds and order-service reports failed orders."),
            severity=Severity.SEV2,
            affected_service=API_GATEWAY,
            detected_at=self.at(self.onset_minute + 5),
            symptoms=["checkout p99 latency ~5s", "order-service error_rate ~20%", "payment errors reported by users"],
        )

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        return ExpectedDiagnosis(
            scenario_id=self.scenario_id,
            incident_type=self.incident_type,
            seed=self.default_seed,
            difficulty=self.difficulty,
            incident_prompt=("Checkout is very slow (p99 above 5 seconds) and some payments fail. "
                             "Investigate the incident and identify the root cause."),
            root_cause=RootCause(
                category="downstream_dependency_latency",
                service=PAYMENT,
                component=f"external payment provider {PROVIDER} (provider.authorize client in payment-service)",
                summary=(f"The external payment provider {PROVIDER} became slow at 15:47: authorisation calls from "
                         f"payment-service take 1.2-6s instead of ~30ms. Calls over the {TIMEOUT_MS}ms client "
                         f"timeout fail with 502, so ~20% of checkouts fail and the rest are seconds slower. "
                         f"payment-service itself, its DB pool and postgres-primary are healthy."),
            ),
            contributing_factors=[
                f"The {TIMEOUT_MS}ms provider timeout is longer than the checkout latency budget.",
                "The circuit breaker trips only on failures, not on slow calls, so it never opened.",
            ],
            required_evidence=["trace_provider_latency", "provider_timeout_logs", "payment_latency_jump"],
            supporting_evidence=["provider_circuit_breaker_logs", "payment_internals_healthy",
                                 "order_payment_dependency", "checkout_latency_errors", "order_payment_errors"],
            distractors=["auth_deploy", "postgres_analytics_query", "partner_rate_limit"],
            incorrect_conclusions=[
                IncorrectConclusion(category="deployment_regression", service=AUTH,
                                    why_wrong="auth-service latency and errors are flat after its deploy and auth is "
                                              "not where checkout time is spent."),
                IncorrectConclusion(category="database_server_overload", service=DATABASE,
                                    why_wrong="The analytics query started 5 minutes after errors began and DB spans "
                                              "stay fast throughout."),
                IncorrectConclusion(category="database_connection_exhaustion", service=PAYMENT,
                                    why_wrong="payments-pool usage and wait time are normal."),
                IncorrectConclusion(category="traffic_spike", service=API_GATEWAY,
                                    why_wrong="Request rates are flat; the rate-limited partner feed was 20 minutes "
                                              "earlier."),
            ],
            recommended_actions=[
                f"Escalate to {PROVIDER} and check its status page; fail over to a secondary provider if one exists "
                "(requires human approval).",
                "Lower the provider timeout and add a slow-call threshold to the circuit breaker.",
                "Alert on provider.authorize latency separately from payment-service latency.",
                "Monitor checkout latency and payment error rate to confirm recovery.",
            ],
        )
