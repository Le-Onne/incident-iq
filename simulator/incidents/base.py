"""Base class every incident scenario implements.

A scenario layers a failure (plus deliberate distractors) on top of the healthy
baseline produced by :mod:`simulator.generator`. It does so through a handful of
hooks; each hook receives the shared seeded RNG so the output stays
deterministic.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta

from simulator.models import EvidenceSignal, ExpectedDiagnosis, GroundTruth, IncidentDataset, IncidentReport
from simulator.traces import PlannedLog, SpanPlan


@dataclass(frozen=True)
class PlannedDeployment:
    service: str
    version: str
    minute: float  # offset into the telemetry window (may be negative)
    author: str
    commit_sha: str
    change_summary: str

    @property
    def id(self) -> str:
        return deployment_id(self.service, self.version)


def deployment_id(service: str, version: str) -> str:
    return f"deploy-{service}-{version}"


def metric_id(service: str, name: str) -> str:
    return f"{service}:{name}"


def ramp(minute: float, start: float, end: float, frm: float, to: float) -> float:
    """Linear interpolation from ``frm`` at ``start`` to ``to`` at ``end`` (clamped)."""
    if minute <= start:
        return frm
    if minute >= end:
        return to
    return frm + (to - frm) * (minute - start) / (end - start)


class Scenario(ABC):
    scenario_id: str
    incident_type: str
    difficulty: str = "medium"
    default_seed: int
    start: datetime
    duration_minutes: int = 90
    onset_minute: int
    checkout_traces_per_minute: int = 2
    browse_traces_per_minute: int = 1

    # ---- helpers ---------------------------------------------------------
    def at(self, minute: float) -> datetime:
        return self.start + timedelta(minutes=minute)

    @property
    def onset(self) -> datetime:
        return self.at(self.onset_minute)

    # ---- hooks -----------------------------------------------------------
    @abstractmethod
    def signals(self) -> list[EvidenceSignal]:
        """Labelled evidence. Metric/deployment record ids are declared here;
        log and trace ids are attached automatically by the generator."""

    def deployments(self) -> list[PlannedDeployment]:
        return []

    def metric_value(self, service: str, metric: str, minute: int, value: float, rng: random.Random) -> float:
        return value

    def adjust_trace(self, plan: SpanPlan, kind: str, minute: float, rng: random.Random) -> str | None:
        """Mutate a healthy trace plan. Return a signal key to label the trace."""
        return None

    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        return []

    def finalize(self, dataset: IncidentDataset, ground_truth: GroundTruth) -> tuple[IncidentDataset, GroundTruth]:
        """Post-process the generated data (variants use it to remove telemetry). Must not use the shared RNG."""
        return dataset, ground_truth

    @abstractmethod
    def incident_report(self) -> IncidentReport: ...

    @abstractmethod
    def expected_diagnosis(self) -> ExpectedDiagnosis: ...
