"""Running systems end to end: the baseline, the published results, and the agent plumbing."""

import json

import pytest

from backend.app.agents.config import AgentSettings
from backend.app.agents.demo import DemoLLM
from backend.app.agents.llm import LLMAPIError, Usage
from evaluation.__main__ import main
from evaluation.runner import (
    RESULTS_DIR,
    AgentSystem,
    BaselineSystem,
    EvaluationError,
    estimate_cost,
    run,
    select,
)
from simulator import ALL_SCENARIOS, get_scenario


def quiet(_):
    pass


def test_select():
    assert len(select()) == 36
    assert select(case_types=["inconclusive"]) == sorted(s for s in ALL_SCENARIOS if s.endswith("_006"))
    assert select(limit=3) == sorted(ALL_SCENARIOS)[:3]
    with pytest.raises(EvaluationError):
        select(["nope_001"])


def test_published_baseline_results_are_reproducible(tmp_path):
    """evaluation/results/baseline is a real run: a fresh run gives the same answers."""
    published = [json.loads(line) for line in (RESULTS_DIR / "baseline" / "cases.jsonl").open()]
    assert len(published) == 36
    result = run(BaselineSystem(), sorted(ALL_SCENARIOS), tmp_path, progress=quiet)
    fresh = {s.scenario_id: s for s in result.scores}
    for row in published:
        score = row["score"]
        now = fresh[score["scenario_id"]]
        assert (now.conclusion, now.category, now.service, now.correct) == (
            score["conclusion"], score["category"], score["service"], score["correct"]), score["scenario_id"]
        assert now.cited_signals == score["cited_signals"]
    summary = json.loads((RESULTS_DIR / "baseline" / "summary.json").read_text())
    assert summary["root_cause_accuracy"] == result.summary.root_cause_accuracy
    assert (tmp_path / "report.md").read_text().startswith("# Evaluation: baseline")


def test_baseline_falls_for_the_red_herring(tmp_path):
    result = run(BaselineSystem(), ["network_failure_004"], tmp_path, progress=quiet)
    s = result.scores[0]
    assert s.false_conclusion and s.category == "resource_exhaustion"


class _Renamed(DemoLLM):
    """Demo reasoning under another name, to test the plumbing only. Never published."""


def _agent_with(llm_factory):
    return AgentSystem(AgentSettings(model="test-model"), llm_factory=llm_factory)


def test_demo_mode_is_never_scored(tmp_path):
    def demo(settings):
        sc = get_scenario("db_connection_exhaustion_001")
        return DemoLLM(sc.incident_report(), sc.expected_diagnosis())

    with pytest.raises(EvaluationError, match="must never be scored"):
        run(_agent_with(demo), ["db_connection_exhaustion_001"], tmp_path, progress=quiet)


def test_agent_plumbing_and_cost(tmp_path):
    def factory(settings):
        sc = get_scenario("queue_backlog_001")
        llm = _Renamed(sc.incident_report(), sc.expected_diagnosis())
        llm.model = "claude-opus-5-5"
        llm.usage = Usage(input_tokens=1_000_000, output_tokens=10_000, cache_read_tokens=800_000)
        return llm

    result = run(_agent_with(factory), ["queue_backlog_001"], tmp_path, progress=quiet)
    d = result.diagnoses[0]
    assert d.system == "agent" and d.conclusion == "root_cause_identified" and d.tool_calls > 0
    assert d.evidence_items and d.cost_usd == pytest.approx(0.2 * 4 + 0.01 * 20 + 0.8 * 0.2)
    assert result.scores[0].correct
    assert result.summary.total_cost_usd == pytest.approx(d.cost_usd)


def test_a_failing_agent_is_scored_as_an_error_and_the_budget_stops_the_run(tmp_path):
    class Broken:
        model = "claude-opus-5-5"

        def __init__(self, settings):
            self.usage = Usage(calls=1, input_tokens=2_000_000)

        def run(self, **kw):
            raise LLMAPIError("RateLimitError: slow down")

    result = run(_agent_with(Broken), ["db_connection_exhaustion_006", "network_failure_006"], tmp_path,
                 budget_usd=1.0, progress=quiet)
    assert len(result.scores) == 1 and result.stopped_early
    s = result.scores[0]
    assert s.error and not s.correct  # a crash never counts as a correct abstention
    assert "Partial run" in (tmp_path / "report.md").read_text()


def test_cost_estimate():
    assert estimate_cost("claude-opus-5-5", 1_000_000, 0, 0, 0) == 4.0
    assert estimate_cost("unknown-model", 1, 1, 0, 0) is None


def test_cli_refuses_the_agent_without_a_key(monkeypatch, capsys):
    monkeypatch.setattr("evaluation.__main__.load_dotenv", lambda *a, **k: None)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert main(["run", "--system", "agent", "--limit", "1"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_cli_list_and_compare(capsys):
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 36 and "insufficient evidence" in out
    assert main(["compare"]) == 0
    table = capsys.readouterr().out
    assert "baseline (rules-v1)" in table and "pending" in table or "agent (" in table


def test_combine_merges_runs_and_rescores(tmp_path):
    a = run(BaselineSystem(), ["db_connection_exhaustion_001"], tmp_path / "a", progress=quiet)
    run(BaselineSystem(), ["network_failure_004"], tmp_path / "b", progress=quiet)
    from evaluation.runner import combine
    merged = combine([tmp_path / "a", tmp_path / "b"], tmp_path / "m", note="sample of 2")
    assert [s.scenario_id for s in merged.scores] == ["db_connection_exhaustion_001", "network_failure_004"]
    assert merged.scores[0].correct == a.scores[0].correct and merged.summary.scenarios == 2
    assert "sample of 2" in (tmp_path / "m" / "report.md").read_text()
