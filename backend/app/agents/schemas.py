"""Data shapes for the investigation engine.

Three groups:

* What the LLM writes at each step (``InvestigationPlan``, ``EvidenceBatch``,
  ``HypothesisBatch``, ``InvestigationRound``, ``RootCauseAnalysis``, ``ReportDraft``).
* Working state kept by the engine (``Evidence``, ``Hypothesis``, ``ToolCallRecord``).
* The final, validated ``InvestigationReport``, which keeps confirmed evidence,
  the probable cause and unverified hypotheses apart and cites evidence by id.

Ids (E1, E2 ... for evidence, H1, H2 ... for hypotheses) are assigned by code,
never by the model, so every citation can be checked.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceSourceName = Literal["logs", "metrics", "traces", "deployments", "dependencies", "incident_history"]
HypothesisStatus = Literal["open", "supported", "refuted", "inconclusive"]
Conclusion = Literal["root_cause_identified", "probable_cause", "insufficient_evidence"]

# Root-cause categories the model is asked to use, so conclusions can be compared across runs.
ROOT_CAUSE_CATEGORIES = (
    "database_connection_exhaustion",
    "database_server_overload",
    "deployment_regression",
    "downstream_dependency_latency",
    "resource_exhaustion",
    "queue_backlog",
    "network_failure",
    "traffic_spike",
    "configuration_error",
    "certificate_error",
    "application_bug",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# LLM outputs
# --------------------------------------------------------------------------- #


class PlannedCheck(_Model):
    tool: str = Field(description="One of the investigation tools.")
    purpose: str = Field(description="What this check should establish.")


class InvestigationPlan(_Model):
    summary: str = Field(description="One or two sentences: what is broken and how the investigation will proceed.")
    affected_service: str
    questions: list[str] = Field(description="The key questions the investigation must answer.")
    checks: list[PlannedCheck] = Field(description="Initial evidence-gathering checks, most informative first.")


class EvidenceFinding(_Model):
    ref: str = Field(description="Your short label for this finding, unique in this answer, e.g. N1, N2.")
    source: EvidenceSourceName
    service: str
    observation: str = Field(
        description="What the data shows, stated factually with numbers and UTC times. No interpretation.")
    record_ids: list[str] = Field(
        description="Exact ids copied from tool output that show this: log ids (log-000123), trace ids, metric "
                    "series ids (payment-service:error_rate), deployment ids, dependency ids (a->b), incident ids.")


class EvidenceBatch(_Model):
    findings: list[EvidenceFinding]
    notes: str = Field("", description="Anything worth knowing that is not a finding (e.g. checks that found nothing).")


class HypothesisDraft(_Model):
    statement: str = Field(description="One short plain sentence (under 20 words) naming a specific, testable "
                                       "cause, e.g. 'A batch job exhausts payment-service's DB pool'.")
    category: str = Field(description="Short snake_case category, e.g. database_connection_exhaustion, "
                                      "deployment_regression, traffic_spike, network_failure.")
    service: str = Field(description="Service where the cause would be.")
    component: str | None = Field(None, description="More specific component, e.g. a pool or version, if known.")
    rationale: str = Field(description="One short sentence: why the evidence makes this plausible.")
    evidence_ids: list[str] = Field(description="E# ids of evidence that motivated it.")
    tests: list[str] = Field(description="Checks that would confirm or refute it.")


class HypothesisBatch(_Model):
    hypotheses: list[HypothesisDraft]


class HypothesisVerdict(_Model):
    hypothesis_id: str = Field(description="H# id being judged.")
    status: Literal["supported", "refuted", "inconclusive"]
    confidence: float = Field(ge=0, le=1, description="How sure you are this hypothesis is the root cause.")
    supporting: list[str] = Field(description="E# ids, or N# refs of your new findings, that support it.")
    contradicting: list[str] = Field(description="E# ids or N# refs that contradict it.")
    reasoning: str = Field(description="One or two short plain sentences (under 40 words) on why. Cite E# ids "
                                       "instead of repeating numbers and record ids.")


class InvestigationRound(_Model):
    findings: list[EvidenceFinding] = Field(description="New evidence gathered in this round.")
    verdicts: list[HypothesisVerdict] = Field(description="One verdict per hypothesis you were asked to test.")


class RuledOut(_Model):
    hypothesis_id: str
    reason: str
    evidence_ids: list[str]


class RootCauseAnalysis(_Model):
    conclusion: Conclusion = Field(
        description="root_cause_identified only if the evidence directly shows the cause and its mechanism; "
                    "probable_cause if it is the best-supported explanation with gaps; insufficient_evidence "
                    "if the evidence does not single out a cause.")
    hypothesis_id: str | None = Field(None, description="H# of the chosen hypothesis, if any.")
    category: str | None = None
    service: str | None = None
    component: str | None = None
    summary: str | None = Field(None, description="One or two short plain sentences (under 40 words): what broke "
                                                 "and how that caused the symptoms. No record ids or long lists of "
                                                 "numbers; those belong in the evidence.")
    confidence: float = Field(ge=0, le=1)
    causal_chain: list[str] = Field(description="Ordered steps from trigger to user-visible symptom, a few words "
                                                "each.")
    evidence_ids: list[str] = Field(description="E# ids that directly support the conclusion.")
    ruled_out: list[RuledOut]
    gaps: list[str] = Field(description="What could not be verified or is still unknown.")


class TimelineEvent(_Model):
    time: datetime
    event: str = Field(description="A few words, e.g. 'Batch job starts'.")
    evidence_ids: list[str]


class ActionDraft(_Model):
    action: str = Field(description="One short imperative sentence.")
    rationale: str = Field(description="One short sentence.")


class UnverifiedNote(_Model):
    hypothesis_id: str
    why_unverified: str = Field(description="One short sentence.")


class ReportDraft(_Model):
    summary: str = Field(description="Two or three short plain sentences (under 60 words in all) for a busy "
                                   "on-call engineer: what is broken, the likely cause, and how sure we are. "
                                   "No record ids or long lists of numbers.")
    confirmed_evidence_ids: list[str] = Field(
        description="E# ids of the observed facts that matter for the conclusion, most important first.")
    timeline: list[TimelineEvent]
    recommended_actions: list[ActionDraft]
    unverified_notes: list[UnverifiedNote] = Field(
        description="For each hypothesis that is neither the conclusion nor ruled out: why it stays unverified.")


# --------------------------------------------------------------------------- #
# Working state
# --------------------------------------------------------------------------- #


class Evidence(_Model):
    id: str
    source: EvidenceSourceName
    service: str
    observation: str
    record_ids: list[str] = Field(description="Ids confirmed to have appeared in tool output.")
    unverified_record_ids: list[str] = Field(
        default_factory=list, description="Ids the model cited that never appeared in any tool output.")
    collected_by: str
    iteration: int = 0

    @property
    def verified(self) -> bool:
        return bool(self.record_ids)


class Hypothesis(_Model):
    id: str
    statement: str
    category: str
    service: str
    component: str | None = None
    rationale: str
    tests: list[str] = Field(default_factory=list)
    status: HypothesisStatus = "open"
    confidence: float = 0.0
    supporting_evidence: list[str] = Field(default_factory=list)
    contradicting_evidence: list[str] = Field(default_factory=list)
    reasoning: str = ""
    created_in_iteration: int = 0


class ToolCallRecord(_Model):
    node: str
    tool: str
    arguments: dict
    ok: bool
    error: str | None = None
    summary: str = ""


# --------------------------------------------------------------------------- #
# Final report
# --------------------------------------------------------------------------- #


class CitedEvidence(_Model):
    evidence_id: str
    source: EvidenceSourceName
    service: str
    observation: str
    record_ids: list[str]


class ProbableCause(_Model):
    hypothesis_id: str | None
    category: str
    service: str
    component: str | None
    summary: str
    confidence: float
    causal_chain: list[str]
    evidence_ids: list[str]


class UnverifiedHypothesis(_Model):
    hypothesis_id: str
    statement: str
    status: HypothesisStatus
    why_unverified: str


class RuledOutHypothesis(_Model):
    hypothesis_id: str
    statement: str
    reason: str
    evidence_ids: list[str]


class RecommendedAction(_Model):
    action: str
    rationale: str
    requires_human_approval: Literal[True] = True


class InvestigationStats(_Model):
    model: str
    iterations: int
    tool_calls: int
    tool_errors: int
    tool_budget: int
    budget_exhausted: bool
    llm_calls: int
    input_tokens: int
    output_tokens: int
    duration_seconds: float


class InvestigationReport(_Model):
    """The investigation's result. Facts, the conclusion and open questions are kept apart."""

    incident_id: str
    title: str
    conclusion: Conclusion
    summary: str
    confirmed_evidence: list[CitedEvidence] = Field(
        description="Observed facts, each backed by record ids that appeared in tool output.")
    probable_cause: ProbableCause | None = Field(description="Null when the evidence is insufficient.")
    unverified_hypotheses: list[UnverifiedHypothesis]
    ruled_out: list[RuledOutHypothesis]
    timeline: list[TimelineEvent]
    recommended_actions: list[RecommendedAction] = Field(
        description="Suggestions only. Nothing is executed; every action needs human approval.")
    evidence_gaps: list[str]
    warnings: list[str] = Field(description="Problems the engine found in the model's output and corrected.")
    stats: InvestigationStats
