"""get_deployments: what changed, when, and how long before a reference time."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from backend.app.tools.base import BaseTool, TimeRangeInput, ToolOutput
from simulator.models import Deployment


class GetDeploymentsInput(TimeRangeInput):
    service: str | None = Field(None, description="Only deployments of this service.")
    reference_time: datetime | None = Field(
        None, description="If set, each deployment gets minutes_before_reference (negative = after it). "
                          "Useful with the incident's detection time or a suspected onset.")
    limit: int = Field(20, ge=1, le=200)

    # Unlike telemetry, deployment history reaches back before the window: start/end default to unbounded.


class DeploymentRecord(Deployment):
    minutes_before_reference: float | None = None


class GetDeploymentsOutput(ToolOutput):
    total_matches: int
    returned: int
    truncated: bool
    deployments: list[DeploymentRecord] = Field(description="Newest first.")


class GetDeploymentsTool(BaseTool[GetDeploymentsInput, GetDeploymentsOutput]):
    name = "get_deployments"
    description = (
        "List deployments (service, version change, author, commit, change summary, status), newest first. "
        "Covers a week of history before the incident window plus any deploys inside it. Filter by service and "
        "time range; pass reference_time to get how many minutes before it each deploy happened."
    )
    input_model = GetDeploymentsInput
    output_model = GetDeploymentsOutput

    def run(self, params: GetDeploymentsInput) -> GetDeploymentsOutput:
        service = self.ctx.require_service(params.service) if params.service else None
        rows = self.ctx.repository.list_deployments(self.ctx.dataset_id, service=service, start=params.start,
                                                    end=params.end)
        page = rows[: params.limit]
        ref = params.reference_time
        records = [
            DeploymentRecord(**d.model_dump(),
                             minutes_before_reference=(round((ref - d.timestamp).total_seconds() / 60, 1)
                                                       if ref else None))
            for d in page
        ]
        return GetDeploymentsOutput(total_matches=len(rows), returned=len(records), truncated=len(rows) > len(records),
                                    deployments=records)
