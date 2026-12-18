"""The LangGraph workflow.

    planner -> evidence_collector -> hypothesis_generator -> investigator --+--> root_cause_analyzer -> report_generator
                                          ^                      |   ^      |
                                          |  all refuted         |   | still open, budget left
                                          +----------------------+   +------+

The investigator loop ends when a hypothesis is supported with enough
confidence, the round limit is reached, or the tool budget is spent.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from backend.app.agents.config import AgentSettings
from backend.app.agents.executor import ToolExecutor
from backend.app.agents.llm import LLMClient
from backend.app.agents.nodes import Deps, Nodes
from backend.app.agents.schemas import InvestigationReport, ToolCallRecord
from backend.app.agents.state import InvestigationState
from backend.app.database import IncidentRepository
from backend.app.services.telemetry import TelemetryStore
from backend.app.tools import ToolContext, build_tools


# observer(kind, payload): "step_started" {node, iteration}, "tool_call" {record}, "step_finished" {node, state}
Observer = Callable[[str, dict[str, Any]], None]

NODE_ORDER = ("planner", "evidence_collector", "hypothesis_generator", "investigator", "root_cause_analyzer",
              "report_generator")


def _observed(name: str, fn, observer: Observer | None):
    if observer is None:
        return fn

    def run(state: InvestigationState):
        observer("step_started", {"node": name, "iteration": state.iteration})
        return fn(state)

    return run


def build_graph(deps: Deps, observer: Observer | None = None):
    n = Nodes(deps)
    g = StateGraph(InvestigationState)
    for name, fn in zip(NODE_ORDER, (n.plan, n.collect, n.generate, n.investigate, n.analyze, n.report)):
        g.add_node(name, _observed(name, fn, observer))

    g.add_edge(START, "planner")
    g.add_edge("planner", "evidence_collector")
    g.add_edge("evidence_collector", "hypothesis_generator")
    g.add_conditional_edges("hypothesis_generator", n.after_generate,
                            {"investigate": "investigator", "analyze": "root_cause_analyzer"})
    g.add_conditional_edges("investigator", n.after_investigate,
                            {"investigate": "investigator", "generate": "hypothesis_generator",
                             "analyze": "root_cause_analyzer"})
    g.add_edge("root_cause_analyzer", "report_generator")
    g.add_edge("report_generator", END)
    return g.compile()


@dataclass
class InvestigationResult:
    report: InvestigationReport
    state: InvestigationState
    tool_calls: list[ToolCallRecord]


def run_investigation(telemetry: TelemetryStore, repository: IncidentRepository, llm: LLMClient,
                      settings: AgentSettings, observer: Observer | None = None) -> InvestigationResult:
    """Run one investigation. ``observer``, if given, is told about every step and tool call as it happens."""
    ctx = ToolContext(telemetry, repository)
    on_call = (lambda record: observer("tool_call", {"record": record})) if observer else None
    executor = ToolExecutor(build_tools(ctx), settings.max_tool_calls, on_call=on_call)
    deps = Deps(llm=llm, executor=executor, settings=settings)
    graph = build_graph(deps, observer)
    initial = InvestigationState(incident=telemetry.incident, window=telemetry.window, services=ctx.known_services)
    # Worst case: 3 fixed steps + (generate + investigate) per round + analyze + report.
    config = {"recursion_limit": 10 + 4 * settings.max_iterations}
    if observer is None:
        final = InvestigationState.model_validate(graph.invoke(initial, config))
    else:
        final, node = initial, None
        for mode, chunk in graph.stream(initial, config, stream_mode=["updates", "values"]):
            if mode == "updates":
                node = next(iter(chunk), None)
            else:
                final = InvestigationState.model_validate(chunk)
                if node is not None:
                    observer("step_finished", {"node": node, "state": final})
                    node = None
    assert final.report is not None
    return InvestigationResult(report=final.report, state=final, tool_calls=list(executor.calls))
