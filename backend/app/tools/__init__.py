"""Investigation tools.

    from backend.app.tools import ToolContext, build_tools

    tools = build_tools(ctx)
    tools["search_logs"](service="payment-service", min_level="ERROR")        # typed, for Python code
    tools["get_metrics"].invoke({"service": "payment-service"})              # JSON in, ToolResult out, for agents
"""

from __future__ import annotations

from typing import Any

from backend.app.tools.base import BaseTool, ToolError, ToolInput, ToolOutput, ToolResult
from backend.app.tools.context import ToolContext
from backend.app.tools.correlate import CorrelateSignalsTool
from backend.app.tools.dependencies import GetServiceDependenciesTool
from backend.app.tools.deployments import GetDeploymentsTool
from backend.app.tools.incidents import GetIncidentHistoryTool
from backend.app.tools.logs import SearchLogsTool
from backend.app.tools.metrics import GetMetricsTool
from backend.app.tools.traces import GetTracesTool

TOOL_CLASSES: tuple[type[BaseTool], ...] = (
    SearchLogsTool,
    GetMetricsTool,
    GetTracesTool,
    GetDeploymentsTool,
    GetServiceDependenciesTool,
    GetIncidentHistoryTool,
    CorrelateSignalsTool,
)


def build_tools(ctx: ToolContext) -> dict[str, BaseTool]:
    return {cls.name: cls(ctx) for cls in TOOL_CLASSES}


def tool_specs() -> list[dict[str, Any]]:
    """JSON tool definitions (name, description, input_schema) for an LLM."""
    return [cls.spec() for cls in TOOL_CLASSES]


__all__ = [
    "TOOL_CLASSES",
    "BaseTool",
    "CorrelateSignalsTool",
    "GetDeploymentsTool",
    "GetIncidentHistoryTool",
    "GetMetricsTool",
    "GetServiceDependenciesTool",
    "GetTracesTool",
    "SearchLogsTool",
    "ToolContext",
    "ToolError",
    "ToolInput",
    "ToolOutput",
    "ToolResult",
    "build_tools",
    "tool_specs",
]
