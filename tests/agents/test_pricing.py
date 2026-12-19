"""Cost estimates and the per-run spending cap."""

from types import SimpleNamespace

import pytest

from backend.app.agents.config import AgentSettings
from backend.app.agents.llm import AnthropicLLM, LLMAPIError, LLMBudgetExceeded
from backend.app.agents.pricing import request_cost
from backend.app.agents.schemas import InvestigationPlan


def test_request_cost():
    assert request_cost("claude-opus-5-5", 1_000_000, 0) == pytest.approx(4.0)
    assert request_cost("claude-haiku-5-5", 50_000, 10_000) == pytest.approx(0.005 + 0.005)
    # a Haiku prompt over 100K tokens (cache included) is billed at the long-prompt rate
    assert request_cost("claude-haiku-5-5", 10_000, 0, cache_read=95_000) == pytest.approx(0.005 + 95_000 * 0.05 / 1e6)
    assert request_cost("some-other-model", 1, 1) is None


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("MAX_COST_USD", "0.25")
    s = AgentSettings.from_env()
    assert (s.model, s.max_cost_usd) == ("claude-haiku-5-5", 0.25)
    monkeypatch.setenv("MAX_COST_USD", "")
    assert AgentSettings.from_env().max_cost_usd is None


class FakeMessages:
    def __init__(self, usage):
        self.usage = usage

    def create(self, **kwargs):
        assert kwargs["model"] == "claude-haiku-5-5" and "fallbacks" not in kwargs
        return SimpleNamespace(
            stop_reason="end_turn", model="claude-haiku-5-5", usage=SimpleNamespace(**self.usage),
            content=[SimpleNamespace(type="text", text=InvestigationPlan(
                summary="s", affected_service="x", questions=[], checks=[]).model_dump_json())])


def _llm(cap, usage):
    client = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages(usage)))
    llm = AnthropicLLM(AgentSettings(model="claude-haiku-5-5", max_cost_usd=cap), client=client)
    llm._schema = lambda output: {}
    return llm


USAGE = dict(input_tokens=40_000, output_tokens=2_000, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def test_cost_is_tracked_per_request():
    llm = _llm(None, USAGE)
    llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)
    assert llm.usage.cost_usd == pytest.approx(0.004 + 0.001)


def test_the_cap_stops_the_run():
    llm = _llm(0.001, USAGE)
    with pytest.raises(LLMBudgetExceeded) as err:
        llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)
    assert not isinstance(err.value, LLMAPIError) and "MAX_COST_USD" in str(err.value)
