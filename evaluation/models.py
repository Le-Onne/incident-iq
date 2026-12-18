"""What a system under test returns for one scenario, and how it is scored."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Conclusion = Literal["root_cause_identified", "probable_cause", "insufficient_evidence", "error"]


class Diagnosis(BaseModel):
    """One system's answer for one scenario, in a form every system can produce."""

    scenario_id: str
    system: str = Field(description="agent or baseline")
    model: str
    conclusion: Conclusion
    category: str | None = None
    service: str | None = None
    component: str | None = None
    confidence: float | None = None
    summary: str = ""
    evidence_items: list[list[str]] = Field(
        default_factory=list, description="Record ids behind each piece of evidence the system stands behind.")
    tool_calls: int = 0
    tool_errors: int = 0
    tool_budget: int | None = None
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None
    duration_seconds: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None

    @property
    def cited_records(self) -> set[str]:
        return {r for item in self.evidence_items for r in item}


class CaseScore(BaseModel):
    scenario_id: str
    incident_type: str
    case_type: str
    difficulty: str
    expected_conclusion: str
    expected_category: str
    expected_service: str
    conclusion: Conclusion
    category: str | None
    service: str | None
    committed: bool = Field(description="Named a cause (root_cause_identified or probable_cause).")
    category_match: bool
    service_match: bool
    correct: bool = Field(description="Right cause on answerable cases; no cause named on inconclusive ones.")
    false_conclusion: bool = Field(description="Named a cause that is wrong, or named one when none can be shown.")
    missed: bool = Field(description="Answerable, but no cause named.")
    cited_signals: list[str]
    required_cited: list[str]
    required_missed: list[str]
    distractors_cited: list[str]
    evidence_precision: float | None
    evidence_recall: float | None
    unlabelled_evidence_items: int = Field(description="Evidence items whose records match no labelled signal.")
    tool_calls: int
    tool_errors: int
    duration_seconds: float
    cost_usd: float | None
    error: str | None


class Summary(BaseModel):
    system: str
    model: str
    created_at: datetime
    scenarios: int
    answerable: int
    inconclusive: int
    root_cause_accuracy: float
    accuracy_answerable: float | None
    correct_abstention_rate: float | None = Field(description="Inconclusive cases where no cause was named.")
    false_conclusion_rate: float
    missed_rate: float
    mean_evidence_precision: float | None
    mean_evidence_recall: float | None
    distractor_citation_rate: float = Field(description="Share of cases that cite at least one distractor.")
    mean_tool_calls: float
    tool_error_rate: float | None
    tool_calls_per_correct: float | None
    latency_mean_s: float
    latency_median_s: float
    latency_p95_s: float
    total_input_tokens: int
    total_output_tokens: int
    total_cost_usd: float | None
    errors: int
    by_case_type: dict[str, dict[str, float | int | None]]
    by_incident_type: dict[str, dict[str, float | int | None]]
