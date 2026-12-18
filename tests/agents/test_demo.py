"""Demo mode: scripted reasoning over real tool calls, and the progress observer."""

import pytest

from backend.app.agents.config import AgentSettings
from backend.app.agents.demo import DEMO_MODEL, DemoLLM
from backend.app.agents.graph import NODE_ORDER, run_investigation
from backend.app.services import TelemetryStore
from simulator import SCENARIOS, get_scenario


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_demo_investigation_passes_the_engine_checks(scenario_id, generated, repository):
    dataset = generated(scenario_id)[0]
    expected = get_scenario(scenario_id).expected_diagnosis()
    seen: list[tuple[str, str | None]] = []
    result = run_investigation(TelemetryStore(dataset), repository, DemoLLM(dataset.incident, expected),
                               AgentSettings(), observer=lambda kind, p: seen.append((kind, p.get("node"))))
    report = result.report
    assert report.conclusion == "root_cause_identified"
    assert report.probable_cause.service == expected.root_cause.service
    assert report.stats.model == DEMO_MODEL
    assert not report.warnings, report.warnings  # every cited record id really came from a tool
    assert len(report.confirmed_evidence) >= 4
    assert all(a.requires_human_approval for a in report.recommended_actions)
    assert len(result.tool_calls) >= 5 and all(c.ok for c in result.tool_calls)

    finished = [node for kind, node in seen if kind == "step_finished"]
    assert finished == list(NODE_ORDER)
    assert [n for k, n in seen if k == "step_started"] == finished
    assert sum(1 for k, _ in seen if k == "tool_call") == len(result.tool_calls)
