"""The investigation graph end to end, with a scripted LLM and the real tools."""

import pytest

from backend.app.agents import AgentSettings, run_investigation
from backend.app.agents.executor import BUDGET_MESSAGE
from backend.app.agents.schemas import (
    EvidenceBatch,
    EvidenceFinding,
    HypothesisBatch,
    InvestigationRound,
    RootCauseAnalysis,
)
from backend.app.agents.testing import ScriptedLLM, Step
from tests.agents import scripts

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def run(env_for, scenario, script, **settings):
    telemetry, repo = env_for(scenario)
    llm = ScriptedLLM(script)
    result = run_investigation(telemetry, repo, llm, AgentSettings(model="scripted", **settings))
    return result, llm


def test_db_investigation_reaches_the_right_conclusion(env_for, generated):
    result, llm = run(env_for, DB, scripts.db_script())
    report = result.report

    assert [node for node, _ in llm.prompts] == ["planner", "evidence_collector", "hypothesis_generator",
                                                 "investigator", "root_cause_analyzer", "report_generator"]
    assert report.conclusion == "root_cause_identified"
    assert (report.probable_cause.service, report.probable_cause.component) == ("payment-service", "payments-pool")
    assert report.probable_cause.hypothesis_id == "H1"
    assert report.probable_cause.evidence_ids == ["E1", "E2", "E3", "E6"]

    # Confirmed evidence is only facts whose record ids really exist in the dataset.
    dataset, truth = generated(DB)
    real_ids = ({lg.id for lg in dataset.logs} | {t.trace_id for t in dataset.traces} | {m.id for m in dataset.metrics}
                | {d.id for d in dataset.deployments})
    assert [e.evidence_id for e in report.confirmed_evidence] == ["E6", "E1", "E2", "E3", "E5"]
    for e in report.confirmed_evidence:
        assert e.record_ids and set(e.record_ids) <= real_ids
    cited = {r for e in report.confirmed_evidence for r in e.record_ids}
    for key in ("pool_timeout_logs", "payment_pool_saturation", "trace_pool_wait", "batch_job_running"):
        assert cited & set(truth.signal(key).record_ids), key

    # Facts, conclusion and open questions stay apart.
    assert {r.hypothesis_id for r in report.ruled_out} == {"H2", "H3"}
    assert [(u.hypothesis_id, u.status) for u in report.unverified_hypotheses] == [("H4", "inconclusive")]
    assert "not examined" in report.unverified_hypotheses[0].why_unverified
    assert all(a.requires_human_approval for a in report.recommended_actions)
    assert [t.time for t in report.timeline] == sorted(t.time for t in report.timeline)
    assert report.warnings == []
    assert report.stats.tool_calls == 7 and report.stats.tool_errors == 0 and report.stats.iterations == 1


def test_regression_investigation_blames_the_inventory_deploy(env_for):
    result, _ = run(env_for, DEPLOY, scripts.regression_script())
    pc = result.report.probable_cause
    assert result.report.conclusion == "root_cause_identified"
    assert (pc.category, pc.service, pc.component) == ("deployment_regression", "inventory-service", "2.4.0")
    assert [r.hypothesis_id for r in result.report.ruled_out] == ["H2"]
    assert "deploy-inventory-service-2.4.0" in result.report.confirmed_evidence[0].record_ids


def test_loop_stops_at_the_iteration_limit(env_for):
    script = scripts.db_script()
    script["investigator"] = [
        Step(InvestigationRound(findings=[], verdicts=[scripts.verdict(h, "inconclusive", 0.4)
                                                       for h in ("H1", "H2", "H3", "H4")]))
        for _ in range(2)]
    script["root_cause_analyzer"] = [Step(RootCauseAnalysis(
        conclusion="insufficient_evidence", confidence=0.3, causal_chain=[], evidence_ids=[], ruled_out=[],
        gaps=["Could not tell pool exhaustion from a database problem"]))]
    script["report_generator"] = [scripts.report_draft(["E1", "E2"])]
    result, llm = run(env_for, DB, script, max_iterations=2)

    assert [n for n, _ in llm.prompts].count("investigator") == 2
    report = result.report
    assert report.conclusion == "insufficient_evidence" and report.probable_cause is None
    assert {u.hypothesis_id for u in report.unverified_hypotheses} == {"H1", "H2", "H3", "H4"}
    assert report.evidence_gaps and report.stats.iterations == 2


def test_all_refuted_sends_the_graph_back_to_hypothesis_generation(env_for):
    script = scripts.db_script()
    script["investigator"] = [
        Step(InvestigationRound(findings=[], verdicts=[scripts.verdict(h, "refuted", 0.0)
                                                       for h in ("H1", "H2", "H3", "H4")])),
        Step(InvestigationRound(findings=[], verdicts=[scripts.verdict("H5", "supported", 0.85, ["E1", "E2"])])),
    ]
    script["hypothesis_generator"].append(Step(HypothesisBatch(hypotheses=[
        scripts.hyp("batch job saturates payments-pool", "database_connection_exhaustion", "payment-service")])))
    script["root_cause_analyzer"][0].output = script["root_cause_analyzer"][0].output.model_copy(
        update={"hypothesis_id": "H5", "ruled_out": []})
    result, llm = run(env_for, DB, script)

    nodes = [n for n, _ in llm.prompts]
    assert nodes[2:6] == ["hypothesis_generator", "investigator", "hypothesis_generator", "investigator"]
    assert result.report.probable_cause.hypothesis_id == "H5"
    assert {r.hypothesis_id for r in result.report.ruled_out} == {"H1", "H2", "H3", "H4"}


def test_tool_budget_is_enforced_and_ends_the_loop(env_for):
    script = scripts.db_script()
    seen = {}

    def collect(results):
        seen["results"] = results
        return EvidenceBatch(findings=[EvidenceFinding(ref="N1", source="logs", service="payment-service",
                                                       observation="errors", record_ids=[])])

    script["evidence_collector"] = [Step(collect, tool_calls=[("search_logs", {"limit": 1})] * 5)]
    script["root_cause_analyzer"][0].output = RootCauseAnalysis(
        conclusion="insufficient_evidence", confidence=0.2, causal_chain=[], evidence_ids=[], ruled_out=[], gaps=[])
    result, llm = run(env_for, DB, script, max_tool_calls=3)

    assert [is_error for _, _, is_error in seen["results"]] == [False, False, False, True, True]
    assert seen["results"][3][1] == BUDGET_MESSAGE
    assert "investigator" not in [n for n, _ in llm.prompts]  # budget gone: straight to analysis
    assert result.report.stats.tool_calls == 3 and result.report.stats.budget_exhausted


def test_invented_record_ids_are_caught(env_for):
    script = scripts.db_script()
    script["evidence_collector"] = [Step(EvidenceBatch(findings=[
        EvidenceFinding(ref="N1", source="logs", service="payment-service", observation="made up",
                        record_ids=["log-999999", "trace-that-does-not-exist"])]))]
    script["hypothesis_generator"] = [Step(HypothesisBatch(hypotheses=[
        scripts.hyp("payments-pool is exhausted", "database_connection_exhaustion", "payment-service", ["E1"])]))]
    script["investigator"] = [Step(InvestigationRound(findings=[], verdicts=[
        scripts.verdict("H1", "supported", 0.95, ["E1"])]))]
    script["root_cause_analyzer"][0].output = script["root_cause_analyzer"][0].output.model_copy(
        update={"evidence_ids": ["E1"], "ruled_out": []})
    script["report_generator"] = [scripts.report_draft(["E1"])]
    result, _ = run(env_for, DB, script, max_iterations=1)

    ev = result.state.evidence[0]
    assert ev.record_ids == [] and ev.unverified_record_ids == ["log-999999", "trace-that-does-not-exist"]
    h1 = result.state.hypotheses[0]
    assert h1.status == "inconclusive"  # "supported" with no verified evidence is not accepted
    report = result.report
    assert report.conclusion == "insufficient_evidence" and report.probable_cause is None
    assert report.confirmed_evidence == []
    joined = " ".join(report.warnings)
    assert "never returned by a tool" in joined and "downgraded to inconclusive" in joined


def test_weak_identification_is_downgraded_to_probable(env_for):
    script = scripts.db_script()
    script["root_cause_analyzer"][0].output = script["root_cause_analyzer"][0].output.model_copy(
        update={"confidence": 0.6, "evidence_ids": ["E1", "E99"]})
    result, _ = run(env_for, DB, script)
    report = result.report
    assert report.conclusion == "probable_cause"
    assert report.probable_cause.evidence_ids == ["E1"]
    assert any("E99" in w for w in report.warnings) and any("downgraded" in w for w in report.warnings)


@pytest.mark.parametrize("scenario, script", [(DB, scripts.db_script), (DEPLOY, scripts.regression_script)])
def test_prompts_carry_the_incident_and_never_the_answer_key(env_for, generated, scenario, script):
    _, llm = run(env_for, scenario, script())
    dataset, truth = generated(scenario)
    planner_prompt = llm.prompts[0][1]
    assert dataset.incident.id in planner_prompt and dataset.incident.title in planner_prompt
    everything = " ".join(p for _, p in llm.prompts)
    for signal in truth.signals:
        assert signal.key not in everything
    assert "ground_truth" not in everything and "root_cause_identified" in llm.prompts[4][1]
