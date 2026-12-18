"""Scripted investigations used by the agent tests.

The tool calls are real (they run against the simulated data); only the LLM's
reasoning is scripted. Record ids are pulled from the actual tool output, the
way a model would copy them.
"""

import json

from backend.app.agents.schemas import (
    ActionDraft,
    EvidenceBatch,
    EvidenceFinding,
    HypothesisBatch,
    HypothesisDraft,
    HypothesisVerdict,
    InvestigationPlan,
    InvestigationRound,
    PlannedCheck,
    ReportDraft,
    RootCauseAnalysis,
    RuledOut,
    TimelineEvent,
    UnverifiedNote,
)
from backend.app.agents.testing import Step


def data(results, i):
    name, content, is_error = results[i]
    assert not is_error, content
    return json.loads(content)


def plan(service):
    return Step(InvestigationPlan(summary=f"Errors on {service}; find where they originate.", affected_service=service,
                                  questions=["Where do errors originate?", "What changed before onset?"],
                                  checks=[PlannedCheck(tool="search_logs", purpose="error logs"),
                                          PlannedCheck(tool="get_deployments", purpose="recent changes")]))


def hyp(statement, category, service, evidence=(), component=None):
    return HypothesisDraft(statement=statement, category=category, service=service, component=component,
                           rationale="fits the evidence so far", evidence_ids=list(evidence), tests=["check timing"])


def verdict(hid, status, confidence, supporting=(), contradicting=(), reasoning="checked"):
    return HypothesisVerdict(hypothesis_id=hid, status=status, confidence=confidence, supporting=list(supporting),
                             contradicting=list(contradicting), reasoning=reasoning)


def report_draft(confirmed, notes=()):
    return Step(ReportDraft(
        summary="Summary for the on-call engineer.", confirmed_evidence_ids=list(confirmed),
        timeline=[TimelineEvent(time="2026-03-10T13:48:00Z", event="batch job starts", evidence_ids=["E6"]),
                  TimelineEvent(time="2026-03-10T13:41:00Z", event="order-service deploy", evidence_ids=["E4"])],
        recommended_actions=[ActionDraft(action="Pause the settlement job", rationale="frees pool connections")],
        unverified_notes=[UnverifiedNote(hypothesis_id=h, why_unverified=w) for h, w in notes]))


# --------------------------------------------------------------------------- #
# Database connection exhaustion: a correct investigation
# --------------------------------------------------------------------------- #


def _db_collect(results):
    logs = data(results, 0)["logs"]
    traces = data(results, 2)["traces"]
    deploys = data(results, 3)["deployments"]
    return EvidenceBatch(findings=[
        EvidenceFinding(ref="N1", source="logs", service="payment-service",
                        observation="All ERROR logs are payments-pool acquisition timeouts at 20/20 in use.",
                        record_ids=[lg["id"] for lg in logs[:5]]),
        EvidenceFinding(ref="N2", source="metrics", service="payment-service",
                        observation="db_pool_in_use pinned at 20 and pool wait ~4.3s from 13:50.",
                        record_ids=["payment-service:db_pool_in_use", "payment-service:db_pool_wait_ms"]),
        EvidenceFinding(ref="N3", source="traces", service="payment-service",
                        observation="Failing traces originate in payment-service db.acquire_connection.",
                        record_ids=[t["trace_id"] for t in traces]),
        EvidenceFinding(ref="N4", source="deployments", service="order-service",
                        observation="order-service 3.9.0 deployed 13:41, 9 minutes before onset.",
                        record_ids=[d["id"] for d in deploys]),
        EvidenceFinding(ref="N5", source="metrics", service="payment-service",
                        observation="payment-service request rate is flat.",
                        record_ids=["payment-service:request_rate"]),
    ])


def _db_investigate(results):
    job = data(results, 0)["logs"]
    return InvestigationRound(
        findings=[
            EvidenceFinding(ref="N1", source="logs", service="payment-service",
                            observation="settlement-reconciliation started 13:48 with 16 workers on payments-pool.",
                            record_ids=[lg["id"] for lg in job]),
            EvidenceFinding(ref="N2", source="metrics", service="postgres-primary",
                            observation="postgres-primary has ~72/200 connections.",
                            record_ids=["postgres-primary:active_connections"]),
            EvidenceFinding(ref="N3", source="dependencies", service="payment-service",
                            observation="payment-service depends on postgres-primary.",
                            record_ids=["payment-service->postgres-primary"]),
        ],
        verdicts=[
            verdict("H1", "supported", 0.9, ["E1", "E2", "E3", "N1"]),
            verdict("H2", "refuted", 0.05, contradicting=["E3"], reasoning="errors originate in payment-service"),
            verdict("H3", "refuted", 0.05, contradicting=["N2"], reasoning="database has headroom"),
            verdict("H4", "inconclusive", 0.1, reasoning="warnings predate onset but were not examined further"),
        ])


def db_script():
    return {
        "planner": [plan("payment-service")],
        "evidence_collector": [Step(_db_collect, tool_calls=[
            ("search_logs", {"min_level": "ERROR", "limit": 20}),
            ("get_metrics", {"service": "payment-service",
                             "metrics": ["db_pool_in_use", "db_pool_wait_ms", "request_rate"]}),
            ("get_traces", {"status": "ERROR", "limit": 5, "include_spans": False}),
            ("get_deployments", {"start": "2026-03-10T13:00:00Z"}),
        ])],
        "hypothesis_generator": [Step(HypothesisBatch(hypotheses=[
            hyp("payments-pool is exhausted, so charges time out", "database_connection_exhaustion",
                "payment-service", ["E1", "E2"], "payments-pool"),
            hyp("order-service 3.9.0 introduced a regression", "deployment_regression", "order-service", ["E4"]),
            hyp("postgres-primary is overloaded", "database_server_overload", "postgres-primary"),
            hyp("auth token cache misses slow requests", "dependency_degradation", "auth-service"),
        ]))],
        "investigator": [Step(_db_investigate, tool_calls=[
            ("search_logs", {"service": "payment-service", "query": "settlement-reconciliation started"}),
            ("get_metrics", {"service": "postgres-primary", "metrics": ["active_connections"]}),
            ("get_service_dependencies", {"service": "payment-service"}),
        ])],
        "root_cause_analyzer": [Step(RootCauseAnalysis(
            conclusion="root_cause_identified", hypothesis_id="H1", category="database_connection_exhaustion",
            service="payment-service", component="payments-pool",
            summary="A batch job holds 16 of 20 payments-pool connections, so checkout requests time out.",
            confidence=0.9, causal_chain=["batch job starts", "pool saturates", "requests time out", "HTTP 500"],
            evidence_ids=["E1", "E2", "E3", "E6"],
            ruled_out=[RuledOut(hypothesis_id="H2", reason="errors originate in payment-service", evidence_ids=["E3"])],
            gaps=["Job schedule history not checked"]))],
        "report_generator": [report_draft(["E6", "E1", "E2", "E3", "E5"],
                                          notes=[("H4", "warnings were present all window; not examined")])],
    }


# --------------------------------------------------------------------------- #
# Deployment regression: a correct investigation
# --------------------------------------------------------------------------- #


def _reg_collect(results):
    logs = data(results, 0)["logs"]
    traces = data(results, 1)["traces"]
    return EvidenceBatch(findings=[
        EvidenceFinding(ref="N1", source="logs", service="inventory-service",
                        observation="TypeError in reserve_stock for BNDL SKUs on v2.4.0.",
                        record_ids=[lg["id"] for lg in logs[:5]]),
        EvidenceFinding(ref="N2", source="traces", service="inventory-service",
                        observation="Failing checkouts end at inventory-service ReserveStock.",
                        record_ids=[t["trace_id"] for t in traces]),
        EvidenceFinding(ref="N3", source="deployments", service="inventory-service",
                        observation="inventory-service 2.3.7 -> 2.4.0 at 09:45.",
                        record_ids=["deploy-inventory-service-2.4.0"]),
    ])


def regression_script():
    return {
        "planner": [plan("order-service")],
        "evidence_collector": [Step(_reg_collect, tool_calls=[
            ("search_logs", {"service": "inventory-service", "min_level": "ERROR", "limit": 10}),
            ("get_traces", {"status": "ERROR", "limit": 5, "include_spans": False}),
            ("get_deployments", {"service": "inventory-service"}),
        ])],
        "hypothesis_generator": [Step(HypothesisBatch(hypotheses=[
            hyp("inventory-service 2.4.0 breaks bundle reservations", "deployment_regression", "inventory-service",
                ["E1", "E3"], "2.4.0"),
            hyp("postgres autovacuum slowed inventory queries", "database_maintenance", "postgres-primary"),
        ]))],
        "investigator": [Step(lambda r: InvestigationRound(findings=[], verdicts=[
            verdict("H1", "supported", 0.92, ["E1", "E2", "E3"]),
            verdict("H2", "refuted", 0.02, contradicting=["E2"], reasoning="vacuum ended before onset"),
        ]))],
        "root_cause_analyzer": [Step(RootCauseAnalysis(
            conclusion="root_cause_identified", hypothesis_id="H1", category="deployment_regression",
            service="inventory-service", component="2.4.0", summary="v2.4.0 throws TypeError reserving bundles.",
            confidence=0.92, causal_chain=["deploy", "TypeError", "order-service 500s"],
            evidence_ids=["E1", "E2", "E3"], ruled_out=[], gaps=[]))],
        "report_generator": [report_draft(["E3", "E1", "E2"])],
    }
