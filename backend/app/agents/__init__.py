"""Investigation engine: a LangGraph workflow that uses Claude and the investigation tools.

    from backend.app.agents import AgentSettings, AnthropicLLM, run_investigation

    result = run_investigation(telemetry, repository, AnthropicLLM(settings), settings)
    result.report  # InvestigationReport
"""

from backend.app.agents.config import AgentSettings
from backend.app.agents.graph import InvestigationResult, build_graph, run_investigation
from backend.app.agents.llm import AnthropicLLM, LLMClient, LLMError, LLMRefusal
from backend.app.agents.report import render_markdown
from backend.app.agents.schemas import InvestigationReport

__all__ = [
    "AgentSettings",
    "AnthropicLLM",
    "InvestigationReport",
    "InvestigationResult",
    "LLMClient",
    "LLMError",
    "LLMRefusal",
    "build_graph",
    "render_markdown",
    "run_investigation",
]
