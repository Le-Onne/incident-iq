"""Request and response bodies of the HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.app.agents.schemas import (
    Evidence,
    Hypothesis,
    InvestigationPlan,
    InvestigationReport,
    RootCauseAnalysis,
    ToolCallRecord,
)
from simulator.models import Severity

RunMode = Literal["demo", "live"]
RunStatus = Literal["queued", "running", "completed", "failed"]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    default_mode: RunMode
    live_available: bool = Field(description="A Claude API key is configured, so live investigations can run.")
    model: str
    metrics_backend: str
    traces_backend: str


class ScenarioInfo(BaseModel):
    id: str
    incident_type: str
    difficulty: str
    title: str
    description: str
    severity: Severity
    affected_service: str
    default_seed: int


class SubmitIncidentRequest(BaseModel):
    scenario_id: str = Field(description="Which simulated incident to open (see GET /api/scenarios).")
    notes: str = Field("", max_length=2000, description="Free-text notes from the reporter.")
    investigate: bool = Field(True, description="Start an investigation right away.")
    mode: RunMode | None = Field(None, description="demo or live (Claude). Default: the server's default mode.")


class StartInvestigationRequest(BaseModel):
    mode: RunMode | None = None


class IncidentSummary(BaseModel):
    id: str
    reference: str = Field(description="The incident report's own id, e.g. INC-2026-0310-01.")
    scenario_id: str
    title: str
    severity: Severity
    affected_service: str
    detected_at: datetime
    submitted_at: datetime
    status: Literal["open", "investigating", "diagnosed", "failed"]
    latest_investigation_id: str | None
    investigation_status: RunStatus | None
    mode: RunMode | None
    conclusion: str | None
    probable_cause: str | None


class IncidentDetail(IncidentSummary):
    description: str
    symptoms: list[str]
    notes: str
    window_start: datetime
    window_end: datetime
    investigation_ids: list[str]


class ApiEvent(BaseModel):
    seq: int
    at: datetime
    type: str = Field(description="queued, started, step_started, tool_call, plan, evidence, hypothesis, analysis, "
                                  "step_finished, report, completed, failed")
    node: str | None = None
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class InvestigationView(BaseModel):
    id: str
    incident_id: str
    mode: RunMode
    model: str
    status: RunStatus
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    current_step: str | None
    error: str | None
    plan: InvestigationPlan | None
    evidence: list[Evidence]
    hypotheses: list[Hypothesis]
    analysis: RootCauseAnalysis | None
    report: InvestigationReport | None
    tool_calls: list[ToolCallRecord]
    events: list[ApiEvent]
