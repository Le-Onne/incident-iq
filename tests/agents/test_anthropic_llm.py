"""AnthropicLLM's tool loop, against a fake Anthropic client (no network)."""

import json
from types import SimpleNamespace

import pytest

from backend.app.agents import AgentSettings, AnthropicLLM, LLMError, LLMRefusal
from backend.app.agents.executor import BUDGET_MESSAGE, ToolExecutor
from backend.app.agents.schemas import InvestigationPlan
from backend.app.services import TelemetryStore
from backend.app.tools import ToolContext, build_tools

DB = "db_connection_exhaustion_001"
PLAN = {"summary": "s", "affected_service": "payment-service", "questions": ["q"], "checks": []}


def text(payload):
    return SimpleNamespace(type="text", text=payload if isinstance(payload, str) else json.dumps(payload))


def tool_use(id_, name, args):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


def response(stop, *blocks, usage=(100, 20)):
    return SimpleNamespace(stop_reason=stop, content=list(blocks), stop_details=None,
                           usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1],
                                                 cache_read_input_tokens=0, cache_creation_input_tokens=0))


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Snapshot messages: the caller keeps appending to the same list.
        self.requests.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        return self.responses.pop(0)


@pytest.fixture
def executor(env_for):
    telemetry, repo = env_for(DB)
    return ToolExecutor(build_tools(ToolContext(telemetry, repo)), max_calls=10)


def llm_with(responses, model="claude-opus-5-5"):
    client = FakeClient(responses)
    return AnthropicLLM(AgentSettings(model=model, effort="high"), client=client), client


def test_tool_loop_round_trip(executor):
    llm, client = llm_with([
        response("tool_use", text("Checking errors."), tool_use("tu_1", "search_logs", {"min_level": "ERROR",
                                                                                         "limit": 2})),
        response("end_turn", text(PLAN)),
    ])
    out = llm.run(node="evidence_collector", system="sys", prompt="go", output=InvestigationPlan,
                  executor=executor.scoped("evidence_collector", 5))
    assert out.affected_service == "payment-service"

    first, second = client.requests
    assert first["model"] == "claude-opus-5-5" and first["system"] == "sys"
    assert first["output_config"]["effort"] == "high"
    assert first["output_config"]["format"]["type"] == "json_schema"
    assert first["betas"] == ["server-side-fallback-2026-07-01"] and first["fallbacks"] == "default"
    assert first["cache_control"] == {"type": "ephemeral"}
    assert {t["name"] for t in first["tools"]} == {"search_logs", "get_metrics", "get_traces", "get_deployments",
                                                    "get_service_dependencies", "get_incident_history", "correlate_signals"}
    assert "thinking" not in first  # Opus 5.5 always thinks; the parameter is left out

    assistant, user = second["messages"][1], second["messages"][2]
    assert assistant["role"] == "assistant" and assistant["content"][1].id == "tu_1"
    result = user["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu_1" and result["is_error"] is False
    assert json.loads(result["content"])["counts_by_service"] == {"payment-service": 296}
    assert executor.used == 1 and executor.calls[0].node == "evidence_collector"
    assert llm.usage.calls == 2 and llm.usage.input_tokens == 200 and llm.usage.output_tokens == 40


def test_tool_errors_and_budget_are_reported_back(executor):
    llm, client = llm_with([
        response("tool_use", tool_use("a", "get_metrics", {"service": "billing"}),
                 tool_use("b", "search_logs", {}), tool_use("c", "search_logs", {})),
        response("end_turn", text(PLAN)),
    ])
    llm.run(node="investigator", system="s", prompt="p", output=InvestigationPlan,
            executor=executor.scoped("investigator", 2))
    results = client.requests[1]["messages"][2]["content"]
    assert [r["is_error"] for r in results] == [True, False, True]
    assert "unknown service" in results[0]["content"]
    assert results[2]["content"] == BUDGET_MESSAGE
    assert executor.used == 2


def test_schema_mismatch_is_retried_then_accepted():
    llm, client = llm_with([response("end_turn", text("not json")), response("end_turn", text(PLAN))])
    out = llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)
    assert out.summary == "s"
    assert "did not match the required schema" in client.requests[1]["messages"][-1]["content"]
    assert "tools" not in client.requests[0]


def test_schema_mismatch_gives_up_eventually():
    llm, _ = llm_with([response("end_turn", text("{}"))] * 3)
    with pytest.raises(LLMError, match="did not match"):
        llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)


def test_refusal_and_truncation_raise():
    llm, _ = llm_with([response("refusal")])
    with pytest.raises(LLMRefusal):
        llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)
    llm, _ = llm_with([response("max_tokens", text('{"summ'))])
    with pytest.raises(LLMError, match="max_tokens"):
        llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)


def test_models_without_server_fallbacks_do_not_send_them():
    llm, client = llm_with([response("end_turn", text(PLAN))], model="claude-haiku-5-5")
    llm.run(node="planner", system="s", prompt="p", output=InvestigationPlan)
    assert "betas" not in client.requests[0] and "fallbacks" not in client.requests[0]
