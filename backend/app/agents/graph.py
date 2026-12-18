"""The LangGraph workflow.

    planner -> evidence_collector -> hypothesis_generator -> investigator --+--> root_cause_analyzer -> report_generator
                                          ^                      |   ^      |
                                          |  all refuted         |   | still open, budget left
                                          +----------------------+   +------+

The investigator loop ends when a hypothesis is supported with enough
confidence, the round limit is reached, or the tool budget is spent.
"""

from __future__ import annotations

from dataclasses import dataclass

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


def build_graph(deps: Deps):
    n = Nodes(deps)
    g = StateGraph(InvestigationState)
    g.add_node("planner", n.plan)
    g.add_node("evidence_collector", n.collect)
    g.add_node("hypothesis_generator", n.generate)
    g.add_node("investigator", n.investigate)
    g.add_node("root_cause_analyzer", n.analyze)
    g.add_node("report_generator", n.report)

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
                      settings: AgentSettings) -> InvestigationResult:
    ctx = ToolContext(telemetry, repository)
    executor = ToolExecutor(build_tools(ctx), settings.max_tool_calls)
    deps = Deps(llm=llm, executor=executor, settings=settings)
    graph = build_graph(deps)
    initial = InvestigationState(incident=telemetry.incident, window=telemetry.window, services=ctx.known_services)
    # Worst case: 3 fixed steps + (generate + investigate) per round + analyze + report.
    limit = 10 + 4 * settings.max_iterations
    final = InvestigationState.model_validate(graph.invoke(initial, {"recursion_limit": limit}))
    assert final.report is not None
    return InvestigationResult(report=final.report, state=final, tool_calls=list(executor.calls))
