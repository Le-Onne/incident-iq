"""get_incident_history: resolved past incidents, as an on-call engineer would search them."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from backend.app.tools.base import BaseTool, ToolInput, ToolOutput
from simulator.models import PastIncident


class GetIncidentHistoryInput(ToolInput):
    service: str | None = Field(None, description="Incidents whose root cause was in, or that involved, this service.")
    query: str | None = Field(
        None, description="Case-insensitive; every term must appear in the title, summary, resolution or tags.")
    category: str | None = Field(None, description="Root cause category, e.g. deployment_regression.")
    limit: int = Field(10, ge=1, le=50)


class GetIncidentHistoryOutput(ToolOutput):
    before: datetime = Field(description="Only incidents that started before this time are visible.")
    total_matches: int
    returned: int
    incidents: list[PastIncident] = Field(description="Newest first.")


class GetIncidentHistoryTool(BaseTool[GetIncidentHistoryInput, GetIncidentHistoryOutput]):
    name = "get_incident_history"
    description = (
        "Search resolved past incidents (title, service, root cause category and summary, resolution, tags). "
        "Similar past incidents suggest hypotheses to test; they are not evidence about the current incident."
    )
    input_model = GetIncidentHistoryInput
    output_model = GetIncidentHistoryOutput

    def run(self, params: GetIncidentHistoryInput) -> GetIncidentHistoryOutput:
        service = self.ctx.require_service(params.service) if params.service else None
        # Nothing from the current incident window onward is "history" yet.
        before = self.ctx.telemetry.window.start
        current_id = self.ctx.telemetry.incident.id
        terms = params.query.lower().split() if params.query else []

        matches: list[PastIncident] = []
        for inc in self.ctx.repository.list_incident_history(before=before, category=params.category):
            if inc.id == current_id:
                continue
            if service and service != inc.service and service not in inc.related_services:
                continue
            if terms:
                text = " ".join([inc.title, inc.root_cause_summary, inc.resolution, inc.root_cause_category,
                                 *inc.tags]).lower()
                if not all(t in text for t in terms):
                    continue
            matches.append(inc)
        page = matches[: params.limit]
        return GetIncidentHistoryOutput(before=before, total_matches=len(matches), returned=len(page), incidents=page)
