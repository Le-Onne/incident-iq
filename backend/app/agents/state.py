"""LangGraph state for one investigation."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.app.agents.schemas import (
    Evidence,
    Hypothesis,
    InvestigationPlan,
    InvestigationReport,
    RootCauseAnalysis,
)
from simulator.models import IncidentReport, TelemetryWindow


class InvestigationState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident: IncidentReport
    window: TelemetryWindow
    services: list[str]
    plan: InvestigationPlan | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    iteration: int = 0
    analysis: RootCauseAnalysis | None = None
    report: InvestigationReport | None = None
    warnings: list[str] = Field(default_factory=list)

    def open_hypotheses(self) -> list[Hypothesis]:
        return [h for h in self.hypotheses if h.status in ("open", "inconclusive")]
