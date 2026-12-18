"""Phase 6 guardrails: rival causes, refuted conclusions, missing data and failing steps."""

import pytest

from backend.app.agents import AgentSettings, run_investigation
from backend.app.agents.llm import LLMAPIError, LLMError
from backend.app.agents.schemas import InvestigationRound, RootCauseAnalysis
from backend.app.agents.testing import ScriptedLLM, Step
from tests.agents import scripts

DB = "db_connection_exhaustion_001"
MISSING = "db_connection_exhaustion_005"  # no traces, no pool metrics


def run(env_for, scenario, script, **settings):
    telemetry, repo = env_for(scenario)
    llm = ScriptedLLM(script)
    return run_investigation(telemetry, repo, llm, AgentSettings(model="scripted", **settings)), llm


def test_a_rival_that_was_not_ruled_out_downgrades_the_conclusion(env_for):
    script = scripts.db_script()
    original = script["investigator"][0].output

    def investigate(results):
        out = original(results)
        verdicts = [v if v.hypothesis_id != "H3" else scripts.verdict("H3", "supported", 0.85,
                                                                       supporting=["E1"], reasoning="also fits")
                    for v in out.verdicts]
        return InvestigationRound(findings=out.findings, verdicts=verdicts)

    script["investigator"][0] = Step(investigate, tool_calls=script["investigator"][0].tool_calls)
    report = run(env_for, DB, script)[0].report
    assert report.conclusion == "probable_cause"
    assert any("H3 not ruled out" in w for w in report.warnings)


def test_a_conclusion_on_a_refuted_hypothesis_is_rejected(env_for):
    script = scripts.db_script()
    analysis = script["root_cause_analyzer"][0].output
    script["root_cause_analyzer"] = [Step(analysis.model_copy(update={
        "hypothesis_id": "H2", "category": "deployment_regression", "service": "order-service"}))]
    report = run(env_for, DB, script)[0].report
    assert report.conclusion == "insufficient_evidence" and report.probable_cause is None
    assert any("refuted" in w for w in report.warnings)


def test_missing_data_is_reported_and_tempers_a_single_source_conclusion(env_for):
    def collect(results):
        logs = scripts.data(results, 0)["logs"]
        return scripts.EvidenceBatch(findings=[
            scripts.EvidenceFinding(ref="N1", source="logs", service="payment-service",
                                    observation="payments-pool acquisition timeouts", record_ids=[lg["id"] for lg in logs[:3]]),
            scripts.EvidenceFinding(ref="N2", source="logs", service="payment-service",
                                    observation="more pool timeouts", record_ids=[lg["id"] for lg in logs[3:6]])])

    script = scripts.db_script()
    script["evidence_collector"] = [Step(collect, tool_calls=[
        ("search_logs", {"min_level": "ERROR", "limit": 20}),
        ("get_traces", {"status": "ERROR", "limit": 5}),
        ("get_metrics", {"service": "payment-service", "metrics": ["db_pool_in_use"]}),
    ])]
    script["hypothesis_generator"] = script["investigator"] = []  # generator fails: no step left
    script["root_cause_analyzer"] = [Step(RootCauseAnalysis(
        conclusion="root_cause_identified", category="database_connection_exhaustion", service="payment-service",
        summary="payments-pool exhausted", confidence=0.9, causal_chain=["pool full", "timeouts"],
        evidence_ids=["E1", "E2"], ruled_out=[], gaps=[]))]
    script["report_generator"] = [scripts.report_draft(["E1", "E2"])]
    result, llm = run(env_for, MISSING, script)
    report = result.report
    gaps = " ".join(report.evidence_gaps)
    assert "get_traces" in gaps and "unknown metric" in gaps
    assert report.conclusion == "probable_cause"
    assert any("single evidence source" in w for w in report.warnings)
    assert any(w.startswith("step failed: hypothesis_generator") for w in report.warnings)
    # the analyzer was told what was missing
    analyzer_prompt = next(p for n, p in llm.prompts if n == "root_cause_analyzer")
    assert "DATA GAPS" in analyzer_prompt and "database_connection_exhaustion, " in analyzer_prompt


def test_a_failed_analysis_or_report_step_still_produces_an_honest_report(env_for):
    script = scripts.db_script()
    script["root_cause_analyzer"] = []
    script["report_generator"] = []
    report = run(env_for, DB, script)[0].report
    assert report.conclusion == "insufficient_evidence"
    assert {w.split(":")[1].strip() for w in report.warnings if w.startswith("step failed")} == {
        "root_cause_analyzer", "report_generator"}


class _FailingLLM(ScriptedLLM):
    def __init__(self, script, node, exc):
        super().__init__(script)
        self.fail_node, self.exc = node, exc

    def run(self, *, node, **kw):
        if node == self.fail_node:
            raise self.exc
        return super().run(node=node, **kw)


@pytest.mark.parametrize("node", ["planner", "investigator"])
def test_api_errors_stop_the_run(env_for, node):
    telemetry, repo = env_for(DB)
    llm = _FailingLLM(scripts.db_script(), node, LLMAPIError("AuthenticationError: invalid x-api-key"))
    with pytest.raises(LLMAPIError):
        run_investigation(telemetry, repo, llm, AgentSettings(model="scripted"))


def test_a_bad_investigator_answer_is_survived(env_for):
    telemetry, repo = env_for(DB)
    llm = _FailingLLM(scripts.db_script(), "investigator", LLMError("investigator: answer did not match"))
    report = run_investigation(telemetry, repo, llm, AgentSettings(model="scripted", max_iterations=2)).report
    assert any(w.startswith("step failed: investigator") for w in report.warnings)
    assert report.conclusion in ("root_cause_identified", "probable_cause")
