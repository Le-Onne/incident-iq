"""Pydantic models for simulated telemetry.

Everything an investigation agent may see (logs, metrics, traces, deployments,
dependencies, the incident report) is modelled here. Ground-truth labels live in
separate models so they can never leak into agent-visible files by accident.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Topology
# --------------------------------------------------------------------------- #


class ComponentKind(str, Enum):
    SERVICE = "service"
    DATABASE = "database"
    QUEUE = "queue"


class Component(_Model):
    name: str
    kind: ComponentKind
    team: str
    description: str


class Dependency(_Model):
    source: str = Field(description="Caller / consumer")
    target: str = Field(description="Callee / resource")
    protocol: str
    critical: bool = True


class Topology(_Model):
    components: list[Component]
    dependencies: list[Dependency]

    def component(self, name: str) -> Component:
        for c in self.components:
            if c.name == name:
                return c
        raise KeyError(name)

    def downstream_of(self, name: str) -> list[str]:
        return [d.target for d in self.dependencies if d.source == name]

    def upstream_of(self, name: str) -> list[str]:
        return [d.source for d in self.dependencies if d.target == name]


# --------------------------------------------------------------------------- #
# Telemetry
# --------------------------------------------------------------------------- #


class LogLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class LogEntry(_Model):
    id: str
    timestamp: datetime
    service: str
    level: LogLevel
    message: str
    version: str
    trace_id: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class MetricPoint(_Model):
    timestamp: datetime
    value: float


class MetricSeries(_Model):
    id: str
    service: str
    name: str
    unit: str
    points: list[MetricPoint]


class SpanStatus(str, Enum):
    OK = "OK"
    ERROR = "ERROR"


class Span(_Model):
    span_id: str
    parent_span_id: str | None
    service: str
    operation: str
    start: datetime
    duration_ms: float
    status: SpanStatus = SpanStatus.OK
    attributes: dict[str, Any] = Field(default_factory=dict)


class Trace(_Model):
    trace_id: str
    root_operation: str
    start: datetime
    duration_ms: float
    status: SpanStatus
    spans: list[Span]


class DeploymentStatus(str, Enum):
    SUCCEEDED = "succeeded"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


class Deployment(_Model):
    id: str
    service: str
    version: str
    previous_version: str
    timestamp: datetime
    author: str
    commit_sha: str
    change_summary: str
    status: DeploymentStatus = DeploymentStatus.SUCCEEDED


class Severity(str, Enum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"


class IncidentReport(_Model):
    """What an on-call engineer (or the agent) is handed when paged."""

    id: str
    title: str
    description: str
    severity: Severity
    affected_service: str
    detected_at: datetime
    symptoms: list[str]


class PastIncident(_Model):
    """A resolved incident from the platform's history (a short postmortem record).

    Agent-visible: history is something a real on-call engineer can look up. It
    deliberately contains look-alikes of both true and false hypotheses.
    """

    id: str
    title: str
    severity: Severity
    service: str = Field(description="Service where the root cause was found")
    related_services: list[str] = Field(default_factory=list)
    started_at: datetime
    resolved_at: datetime
    root_cause_category: str
    root_cause_summary: str
    resolution: str
    tags: list[str] = Field(default_factory=list)


class TelemetryWindow(_Model):
    start: datetime
    end: datetime
    resolution_seconds: int


class IncidentDataset(_Model):
    """Agent-visible bundle for one scenario."""

    scenario_id: str
    seed: int
    window: TelemetryWindow
    incident: IncidentReport
    topology: Topology
    deployments: list[Deployment]
    logs: list[LogEntry]
    metrics: list[MetricSeries]
    traces: list[Trace]


# --------------------------------------------------------------------------- #
# Ground truth (never shown to the agent)
# --------------------------------------------------------------------------- #


class EvidenceRole(str, Enum):
    ROOT_CAUSE = "root_cause"  # directly demonstrates the root cause
    SUPPORTING = "supporting"  # consistent with / downstream of the root cause
    SYMPTOM = "symptom"  # the user-visible effect
    DISTRACTOR = "distractor"  # looks suspicious but is unrelated


class EvidenceSource(str, Enum):
    LOGS = "logs"
    METRICS = "metrics"
    TRACES = "traces"
    DEPLOYMENTS = "deployments"
    DEPENDENCIES = "dependencies"


class EvidenceSignal(_Model):
    """A labelled piece of evidence, plus the concrete records that carry it."""

    key: str
    source: EvidenceSource
    service: str
    role: EvidenceRole
    description: str
    record_ids: list[str] = Field(default_factory=list)


class RootCause(_Model):
    category: str
    service: str
    component: str
    summary: str


class IncorrectConclusion(_Model):
    category: str
    service: str
    why_wrong: str


CaseType = Literal["standard", "straightforward", "multi_factor", "misleading", "missing_data", "inconclusive"]
ExpectedConclusion = Literal["root_cause_identified", "insufficient_evidence"]


class ExpectedDiagnosis(_Model):
    """Hand-authored answer key, committed to evaluation/scenarios/."""

    scenario_id: str
    incident_type: str
    seed: int
    difficulty: str
    incident_prompt: str
    root_cause: RootCause
    contributing_factors: list[str]
    required_evidence: list[str] = Field(
        description="Signal keys a correct investigation must cite."
    )
    supporting_evidence: list[str]
    distractors: list[str]
    incorrect_conclusions: list[IncorrectConclusion]
    recommended_actions: list[str]
    case_type: CaseType = Field(
        "standard", description="standard, straightforward, multi_factor, misleading, missing_data or inconclusive")
    expected_conclusion: ExpectedConclusion = Field(
        "root_cause_identified",
        description="insufficient_evidence when the data cannot single out the cause, so a correct "
                    "investigation must not commit to one (root_cause still records what really happened).")


class GroundTruth(_Model):
    scenario_id: str
    seed: int
    onset: datetime
    signals: list[EvidenceSignal]

    def signal(self, key: str) -> EvidenceSignal:
        for s in self.signals:
            if s.key == key:
                return s
        raise KeyError(key)
