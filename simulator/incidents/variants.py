"""Evaluation variants: five harder or easier versions of each core scenario.

Each variant keeps its base scenario's story and hidden root cause, uses a new
seed and an earlier date, and changes what the investigator gets to see:

* ``straightforward``: the distractor deployments and distractor logs are removed.
* ``multi_factor``:    the root-cause component was scaled down 15 minutes before
                       onset. The scale-down is a real contributing factor, not the cause.
* ``misleading``:      a harmless deployment lands on a service in the failing request
                       path a few minutes before onset, and an unrelated background job in
                       auth-service logs a loud burst of errors (more than the real failure)
                       with a different failure signature, starting 25 minutes before onset.
* ``missing_data``:    no traces (tracing pipeline outage) and no root-cause metric
                       series (not instrumented). The cause is still visible in logs.
* ``inconclusive``:    the decisive evidence is gone: no traces, no logs from labelled
                       root-cause, symptom or supporting signals, no root-cause metrics.
                       Only symptom metrics, healthy signals and the distractors remain,
                       so a correct investigation must not name a cause.

The core scenarios are untouched (variants subclass them), so their datasets
stay byte-identical. The answer key of every variant is derived from its base's
and lists only the signals that still exist in the variant's data.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import timedelta
from typing import ClassVar

from simulator.incidents.base import PlannedDeployment, Scenario, deployment_id, metric_id
from simulator.incidents.db_connection_exhaustion import DbConnectionExhaustion
from simulator.incidents.deployment_regression import DeploymentRegression
from simulator.incidents.downstream_latency import DownstreamLatency
from simulator.incidents.network_failure import NetworkFailure
from simulator.incidents.queue_backlog import QueueBacklog
from simulator.incidents.resource_exhaustion import ResourceExhaustion
from simulator.models import (
    EvidenceRole,
    EvidenceSignal,
    EvidenceSource,
    ExpectedDiagnosis,
    GroundTruth,
    IncidentDataset,
    IncidentReport,
    IncorrectConclusion,
    LogLevel,
    MetricPoint,
    MetricSeries,
)
from simulator.services.catalog import BASELINE_VERSIONS, QUEUE
from simulator.traces import PlannedLog

KINDS = ("straightforward", "multi_factor", "misleading", "missing_data", "inconclusive")
DAYS_EARLIER = 9  # variant k starts k * 9 days before its base, so it never sees its own base's postmortem


class VariantError(ValueError):
    pass


@dataclass(frozen=True)
class MisleadingDeploy:
    service: str
    minute: float
    change_summary: str
    author: str = "d.chen"
    commit_sha: str = "9c1e7b2"


@dataclass(frozen=True)
class Spec:
    """Per-base choices the generic kinds need."""

    misleading: MisleadingDeploy
    scaled_component: str  # usually the root-cause service
    scale_message: str
    red_herring: str = ("Scheduled job session-cleanup failed: connection refused to redis-sessions:6379 "
                        "(will retry in 60s)")


SPECS: dict[type[Scenario], Spec] = {
    DbConnectionExhaustion: Spec(
        MisleadingDeploy("payment-service", 46.0, "Upgrade payment provider SDK to 9.4.1 (no API changes)"),
        "payment-service", "Scaled deployment payment-service from 6 to 4 replicas (scheduled off-peak scale-down)"),
    DeploymentRegression: Spec(
        MisleadingDeploy("order-service", 42.0, "Refactor checkout request validation messages"),
        "inventory-service",
        "Scaled deployment inventory-service from 6 to 4 replicas (scheduled off-peak scale-down)"),
    DownstreamLatency: Spec(
        MisleadingDeploy("payment-service", 43.0, "Add receipt e-mail template for wallet payments"),
        "payment-service", "Scaled deployment payment-service from 6 to 4 replicas (scheduled off-peak scale-down)"),
    NetworkFailure: Spec(
        MisleadingDeploy("order-service", 43.0, "Add order notes field to the order API response"),
        "order-service", "Scaled deployment order-service from 6 to 4 replicas (scheduled off-peak scale-down)",
        red_herring="Scheduled job token-cleanup failed: java.lang.OutOfMemoryError: Java heap space in batch "
                    "worker (job will retry)"),
    QueueBacklog: Spec(
        MisleadingDeploy("order-service", 39.0, "Localise order confirmation e-mails (de, fr)"),
        QUEUE, "Consumer group fulfilment-workers scaled from 6 to 4 members (scheduled off-peak scale-down)"),
    ResourceExhaustion: Spec(
        MisleadingDeploy("inventory-service", 48.0, "Add pagination to the SKU search endpoint"),
        "inventory-service",
        "Scaled deployment inventory-service from 6 to 4 replicas (scheduled off-peak scale-down)"),
}

SCALE_KEY = "capacity_scale_down"
RED_HERRING_KEY = "background_job_errors"
RED_HERRING_SERVICE = "auth-service"
SCALE_METRIC = "replicas_available"
MISLEADING_KEY = "recent_unrelated_deploy"
_FINAL_KEYS: dict[str, list[str]] = {}
DIFFICULTY = {"straightforward": "easy", "multi_factor": "hard", "misleading": "hard", "missing_data": "hard",
              "inconclusive": "hard"}


@dataclass
class Plan:
    """What a variant removes or adds, worked out from the base's declared signals."""

    remove_deployments: set[str] = field(default_factory=set)  # before generation, keeps versions consistent
    drop_kinds: dict[str, set[str]] = field(default_factory=dict)  # signal key -> {"logs", "traces"}
    drop_metric_ids: set[str] = field(default_factory=set)
    drop_all_traces: bool = False


def _bump(version: str, steps: int = 1) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    return f"{major}.{minor}.{patch + steps}"


def _vkey(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


class VariantMixin:
    """Mixed into a subclass of a core scenario; see :func:`make_variant`."""

    base: ClassVar[type[Scenario]]
    kind: ClassVar[str]
    index: ClassVar[int]

    # ---- the plan ----------------------------------------------------------
    def _base_signals(self) -> list[EvidenceSignal]:
        return super().signals()  # type: ignore[misc]

    def _plan(self) -> Plan:
        plan = Plan()
        signals = self._base_signals()
        if self.kind == "straightforward":
            for s in signals:
                if s.role == EvidenceRole.DISTRACTOR:
                    plan.remove_deployments |= {r for r in s.record_ids if r.startswith("deploy-")}
                    plan.drop_kinds[s.key] = {"logs", "traces"}
        elif self.kind == "missing_data":
            plan.drop_all_traces = True
            for s in signals:
                if s.role == EvidenceRole.ROOT_CAUSE:
                    plan.drop_metric_ids |= {r for r in s.record_ids if ":" in r}
        elif self.kind == "inconclusive":
            plan.drop_all_traces = True
            for s in signals:
                if s.role in (EvidenceRole.ROOT_CAUSE, EvidenceRole.SYMPTOM, EvidenceRole.SUPPORTING):
                    plan.drop_kinds[s.key] = {"logs", "traces"}
                rc_service = super().expected_diagnosis().root_cause.service  # type: ignore[misc]
                if s.role == EvidenceRole.ROOT_CAUSE or (s.role == EvidenceRole.SUPPORTING and s.service == rc_service):
                    # mechanism metrics of the failing component were not instrumented
                    plan.drop_metric_ids |= {r for r in s.record_ids if ":" in r}
                if s.role == EvidenceRole.ROOT_CAUSE:
                    plan.remove_deployments |= {r for r in s.record_ids if r.startswith("deploy-")}
        return plan

    def _misleading_deploy(self) -> PlannedDeployment:
        spec = SPECS[self.base].misleading
        versions = [BASELINE_VERSIONS[spec.service]] + [
            d.version for d in super().deployments() if d.service == spec.service]  # type: ignore[misc]
        version = _bump(max(versions, key=_vkey), 3)
        return PlannedDeployment(spec.service, version, spec.minute, spec.author, spec.commit_sha,
                                 spec.change_summary)

    def _final_signal_keys(self) -> list[str]:
        """Signals that still have records in this variant's data (generated once per process)."""
        if self.scenario_id not in _FINAL_KEYS:
            from simulator.generator import generate

            _FINAL_KEYS[self.scenario_id] = [sig.key for sig in generate(self)[1].signals]
        return _FINAL_KEYS[self.scenario_id]

    # ---- generation hooks ----------------------------------------------------
    def _signals_for_generation(self) -> list[EvidenceSignal]:
        plan = self._plan()
        out = []
        for s in self._base_signals():
            if s.record_ids and all(r in plan.remove_deployments for r in s.record_ids) \
                    and s.source == EvidenceSource.DEPLOYMENTS:
                continue  # the deployment no longer exists
            if s.record_ids:
                s = s.model_copy(update={"record_ids": [r for r in s.record_ids if r not in plan.remove_deployments]})
            out.append(s)
        if self.kind == "multi_factor":
            spec = SPECS[self.base]
            # Declared with the scale-down log only; finalize() adds the metric series it creates.
            out.append(EvidenceSignal(
                key=SCALE_KEY, source=EvidenceSource.LOGS, service=spec.scaled_component,
                role=EvidenceRole.SUPPORTING,
                description=f"{spec.scaled_component} lost a third of its capacity 15 minutes before onset "
                            f"(6 -> 4, log and {SCALE_METRIC} metric); this amplifies the impact but does not "
                            f"cause the failure."))
        if self.kind == "misleading":
            d = self._misleading_deploy()
            out.append(EvidenceSignal(
                key=MISLEADING_KEY, source=EvidenceSource.DEPLOYMENTS, service=d.service,
                role=EvidenceRole.DISTRACTOR,
                description=f"{d.service} v{d.version} deployed {self.onset_minute - d.minute:.0f} minutes before "
                            f"onset; the change is unrelated and errors do not originate in it.",
                record_ids=[d.id]))
            out.append(EvidenceSignal(
                key=RED_HERRING_KEY, source=EvidenceSource.LOGS, service=RED_HERRING_SERVICE,
                role=EvidenceRole.DISTRACTOR,
                description="A background job in auth-service fails loudly from 25 minutes before onset; it is "
                            "off the request path, auth-service metrics stay healthy and failing requests do "
                            "not touch it."))
        return out

    def signals(self) -> list[EvidenceSignal]:
        return self._signals_for_generation()

    def deployments(self) -> list[PlannedDeployment]:
        plan = self._plan()
        out = [d for d in super().deployments() if d.id not in plan.remove_deployments]  # type: ignore[misc]
        if self.kind == "misleading":
            out.append(self._misleading_deploy())
        return out

    def extra_logs(self, rng: random.Random) -> list[PlannedLog]:
        logs = super().extra_logs(rng)  # type: ignore[misc]
        plan = self._plan()
        removed = [d for d in super().deployments() if d.id in plan.remove_deployments]  # type: ignore[misc]
        declared = {s.key for s in self._signals_for_generation()}

        def rollout_chatter(p: PlannedLog) -> bool:  # untagged start-up logs of a removed deployment
            return p.signal_key is None and any(
                p.service == d.service and d.minute <= p.minute <= d.minute + 2 for d in removed)

        out = []
        for p in logs:
            if rollout_chatter(p):
                continue
            if p.signal_key and p.signal_key not in declared:
                continue  # its signal no longer exists (e.g. a removed deployment's logs)
            out.append(p)  # logs of dropped signals go in finalize(), after ids are assigned
        if self.kind == "misleading":
            d = self._misleading_deploy()
            out.append(PlannedLog(d.service, LogLevel.INFO, f"Starting {d.service} v{d.version} (commit {d.commit_sha})",
                                  minute=d.minute + 0.1))
            out.append(PlannedLog(d.service, LogLevel.INFO, "Readiness probe passed; serving traffic",
                                  minute=d.minute + 0.7))
            message = SPECS[self.base].red_herring
            for minute in range(self.onset_minute - 25, self.duration_minutes):
                for _ in range(rng.randint(12, 18)):
                    out.append(PlannedLog(RED_HERRING_SERVICE, LogLevel.ERROR, message,
                                          minute=minute + rng.random(), attributes={"job": message.split()[2]},
                                          signal_key=RED_HERRING_KEY))
        if self.kind == "multi_factor":
            spec = SPECS[self.base]
            out.append(PlannedLog(spec.scaled_component, LogLevel.INFO, spec.scale_message,
                                  minute=self.onset_minute - 15 + rng.random() * 0.5,
                                  attributes={"replicas_before": 6, "replicas_after": 4}, signal_key=SCALE_KEY))
        return out

    def finalize(self, dataset: IncidentDataset, truth: GroundTruth) -> tuple[IncidentDataset, GroundTruth]:
        plan = self._plan()
        labels: dict[str, str] = {}
        for s in truth.signals:
            for r in s.record_ids:
                labels[r] = s.key

        def dropped(record_id: str, kind: str) -> bool:
            key = labels.get(record_id)
            return key is not None and kind in plan.drop_kinds.get(key, set())

        logs = [lg for lg in dataset.logs if not dropped(lg.id, "logs")]
        traces = [] if plan.drop_all_traces else [t for t in dataset.traces if not dropped(t.trace_id, "traces")]
        metrics = [m for m in dataset.metrics if m.id not in plan.drop_metric_ids]
        if self.kind == "multi_factor":
            spec = SPECS[self.base]
            change = self.onset_minute - 15
            metrics.append(MetricSeries(
                id=metric_id(spec.scaled_component, SCALE_METRIC), service=spec.scaled_component, name=SCALE_METRIC,
                unit="count", points=[MetricPoint(timestamp=self.at(m), value=6.0 if m < change else 4.0)
                                      for m in range(self.duration_minutes)]))
        dataset = dataset.model_copy(update={"logs": logs, "traces": traces, "metrics": metrics})

        present = ({lg.id for lg in logs} | {t.trace_id for t in traces} | {m.id for m in metrics}
                   | {d.id for d in dataset.deployments}
                   | {f"{d.source}->{d.target}" for d in dataset.topology.dependencies})
        signals = []
        for s in truth.signals:
            ids = [r for r in s.record_ids if r in present]
            if s.key == SCALE_KEY:
                ids.append(metric_id(SPECS[self.base].scaled_component, SCALE_METRIC))
            if ids:
                signals.append(s.model_copy(update={"record_ids": ids}))
        if self.kind == "inconclusive" and any(sig.role == EvidenceRole.ROOT_CAUSE for sig in signals):
            raise VariantError(f"{self.scenario_id}: root-cause evidence left in an inconclusive variant")
        return dataset, truth.model_copy(update={"signals": signals})

    # ---- report and answer key -------------------------------------------
    def incident_report(self) -> IncidentReport:
        base = super().incident_report()  # type: ignore[misc]
        return base.model_copy(update={"id": f"INC-{self.start:%Y-%m%d}-{10 + self.index:02d}"})

    def expected_diagnosis(self) -> ExpectedDiagnosis:
        base: ExpectedDiagnosis = super().expected_diagnosis()  # type: ignore[misc]
        keep = set(self._final_signal_keys())
        required = [k for k in base.required_evidence if k in keep]
        supporting = [k for k in base.supporting_evidence if k in keep]
        distractors = [k for k in base.distractors if k in keep]
        contributing = list(base.contributing_factors)
        wrong = list(base.incorrect_conclusions)
        if self.kind == "multi_factor":
            spec = SPECS[self.base]
            supporting.append(SCALE_KEY)
            contributing.append(f"{spec.scaled_component} had been scaled down from 6 to 4 15 minutes before onset, "
                                f"leaving less headroom and making the impact worse.")
            if not any(c.category == "resource_exhaustion" and c.service == spec.scaled_component for c in wrong) \
                    and base.root_cause.category != "resource_exhaustion":
                wrong.append(IncorrectConclusion(
                    category="resource_exhaustion", service=spec.scaled_component,
                    why_wrong="The scale-down reduced headroom but did not cause the failure; the failure mechanism "
                              "is unchanged."))
        if self.kind == "misleading":
            d = self._misleading_deploy()
            distractors += [MISLEADING_KEY, RED_HERRING_KEY]
            if not any(c.category == "deployment_regression" and c.service == d.service for c in wrong):
                wrong.append(IncorrectConclusion(
                    category="deployment_regression", service=d.service,
                    why_wrong=f"v{d.version} ({d.change_summary}) is unrelated; errors do not originate in the "
                              f"changed code and the failure mechanism is unchanged."))
        return base.model_copy(update={
            "scenario_id": self.scenario_id, "seed": self.default_seed, "difficulty": self.difficulty,
            "case_type": self.kind, "required_evidence": required, "supporting_evidence": supporting,
            "distractors": distractors, "contributing_factors": contributing, "incorrect_conclusions": wrong,
            "expected_conclusion": "insufficient_evidence" if self.kind == "inconclusive" else "root_cause_identified",
        })


def make_variant(base: type[Scenario], kind: str, index: int) -> type[Scenario]:
    if kind not in KINDS:
        raise VariantError(f"unknown variant kind {kind!r}")
    prefix = base.scenario_id.rsplit("_", 1)[0]
    attrs = {
        "base": base, "kind": kind, "index": index,
        "scenario_id": f"{prefix}_{index + 1:03d}",
        "default_seed": base.default_seed + 100 * index,
        "start": base.start - timedelta(days=DAYS_EARLIER * index),
        "difficulty": DIFFICULTY[kind],
        "__doc__": f"{kind} variant of {base.scenario_id}.",
    }
    return type(f"{base.__name__}{kind.title().replace('_', '')}", (VariantMixin, base), attrs)


BASES = (DbConnectionExhaustion, DeploymentRegression, DownstreamLatency, ResourceExhaustion, QueueBacklog,
         NetworkFailure)
VARIANTS: dict[str, type[Scenario]] = {
    cls.scenario_id: cls
    for cls in (make_variant(base, kind, i) for base in BASES for i, kind in enumerate(KINDS, start=1))
}

__all__ = ["KINDS", "VARIANTS", "VariantError", "make_variant", "deployment_id"]
