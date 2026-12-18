"""Deterministic telemetry generator.

``generate(scenario, seed)`` produces an agent-visible :class:`IncidentDataset`
and a hidden :class:`GroundTruth`. The same scenario and seed always produce
byte-identical output: all randomness flows from one ``random.Random(seed)``
and every collection is iterated in a fixed order.
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

from simulator.incidents.base import PlannedDeployment, Scenario, deployment_id, metric_id
from simulator.models import (
    Deployment,
    EvidenceSignal,
    GroundTruth,
    IncidentDataset,
    LogEntry,
    MetricPoint,
    MetricSeries,
    TelemetryWindow,
    Trace,
)
from simulator.services.catalog import (
    ALL_COMPONENTS,
    BACKGROUND_LOGS,
    BASELINE_VERSIONS,
    HTTP_SERVICES,
    METRIC_PROFILES,
    build_topology,
)
from simulator.traces import BROWSE, CHECKOUT, PLAN_BUILDERS, PlannedLog, render

HISTORY_DAYS = 7
AUTHORS = ["a.tan", "m.rahman", "j.okafor", "s.lim", "k.nguyen", "r.patel"]


class GenerationError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Deployments
# --------------------------------------------------------------------------- #


def _previous_patch(version: str, steps: int) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    patch -= steps
    while patch < 0:
        minor -= 1
        patch += 10
    return f"{major}.{minor}.{patch}"


def _sha(rng: random.Random) -> str:
    return f"{rng.getrandbits(28):07x}"


def _history(rng: random.Random) -> list[PlannedDeployment]:
    """Routine, healthy deployments over the week before the window.

    Each service's last historical deploy lands on its baseline version.
    """
    summaries = [
        "Update dependencies", "Improve structured logging", "Add request metrics labels",
        "Refactor config loading", "Fix typo in error message", "Tune HTTP client timeouts",
    ]
    out: list[PlannedDeployment] = []
    for service in HTTP_SERVICES:
        n = rng.randint(1, 2)
        # minutes before the window starts, most recent last
        offsets = sorted((float(rng.randint(6 * 60, HISTORY_DAYS * 24 * 60)) for _ in range(n)), reverse=True)
        for i, off in enumerate(offsets):
            version = _previous_patch(BASELINE_VERSIONS[service], n - 1 - i)
            out.append(PlannedDeployment(service, version, -off, rng.choice(AUTHORS), _sha(rng), rng.choice(summaries)))
    return out


def _build_deployments(scenario: Scenario, rng: random.Random) -> list[Deployment]:
    planned = _history(rng) + scenario.deployments()
    planned.sort(key=lambda p: (p.minute, p.service))
    current: dict[str, str] = {}
    result: list[Deployment] = []
    for p in planned:
        prev = current.get(p.service) or _previous_patch(p.version, 1)
        result.append(Deployment(id=p.id, service=p.service, version=p.version, previous_version=prev,
                                 timestamp=scenario.at(p.minute), author=p.author, commit_sha=p.commit_sha,
                                 change_summary=p.change_summary))
        current[p.service] = p.version
    ids = [d.id for d in result]
    if len(ids) != len(set(ids)):
        raise GenerationError(f"duplicate deployment ids: {ids}")
    return result


def _version_lookup(deployments: list[Deployment]):
    by_service: dict[str, list[Deployment]] = {}
    for d in deployments:
        by_service.setdefault(d.service, []).append(d)

    def version_at(service: str, ts: datetime) -> str:
        version = BASELINE_VERSIONS[service]
        for d in by_service.get(service, []):
            if d.timestamp <= ts:
                version = d.version
        return version

    return version_at


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #


def _build_metrics(scenario: Scenario, rng: random.Random) -> list[MetricSeries]:
    series: list[MetricSeries] = []
    for service in ALL_COMPONENTS:
        for prof in METRIC_PROFILES[service]:
            points = []
            for m in range(scenario.duration_minutes):
                v = prof.mean + rng.gauss(0, prof.mean * prof.noise)
                v = scenario.metric_value(service, prof.name, m, v, rng)
                v = max(prof.lo, v if prof.hi is None else min(prof.hi, v))
                points.append(MetricPoint(timestamp=scenario.at(m), value=round(v, 2)))
            series.append(MetricSeries(id=metric_id(service, prof.name), service=service, name=prof.name,
                                       unit=prof.unit, points=points))
    return series


# --------------------------------------------------------------------------- #
# Traces and logs
# --------------------------------------------------------------------------- #


def _build_traces(scenario: Scenario, rng: random.Random, version_at) -> tuple[list[Trace], list[PlannedLog], dict]:
    traces: list[Trace] = []
    logs: list[PlannedLog] = []
    labels: dict[str, str] = {}
    for m in range(scenario.duration_minutes):
        kinds = [CHECKOUT] * scenario.checkout_traces_per_minute + [BROWSE] * scenario.browse_traces_per_minute
        for kind in kinds:
            minute = m + rng.random()
            plan = PLAN_BUILDERS[kind](rng)
            key = scenario.adjust_trace(plan, kind, minute, rng)
            trace, span_logs = render(plan, scenario.at(minute), rng, version_at, scenario.start)
            traces.append(trace)
            logs.extend(span_logs)
            if key:
                labels[trace.trace_id] = key
    traces.sort(key=lambda t: (t.start, t.trace_id))
    return traces, logs, labels


def _poisson(rng: random.Random, lam: float) -> int:
    threshold, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= threshold:
            return k
        k += 1


def _background_logs(scenario: Scenario, rng: random.Random) -> list[PlannedLog]:
    out: list[PlannedLog] = []
    for service in ALL_COMPONENTS:
        for tpl in BACKGROUND_LOGS[service]:
            for m in range(scenario.duration_minutes):
                for _ in range(_poisson(rng, tpl.per_minute)):
                    params = {k: rng.choice(v) for k, v in tpl.params.items()}
                    out.append(PlannedLog(service, tpl.level, tpl.template.format(**params), minute=m + rng.random()))
    return out


def _finalise_logs(planned: list[PlannedLog], scenario: Scenario, version_at) -> tuple[list[LogEntry], dict]:
    window_end = scenario.duration_minutes
    planned = [p for p in planned if 0 <= p.minute < window_end]
    planned.sort(key=lambda p: (round(p.minute, 6), p.service, p.message, p.trace_id or ""))
    entries: list[LogEntry] = []
    labels: dict[str, str] = {}
    for i, p in enumerate(planned, start=1):
        ts = scenario.at(p.minute).replace(microsecond=(scenario.at(p.minute).microsecond // 1000) * 1000)
        entry = LogEntry(id=f"log-{i:06d}", timestamp=ts, service=p.service, level=p.level, message=p.message,
                         version=version_at(p.service, ts), trace_id=p.trace_id, attributes=p.attributes)
        entries.append(entry)
        if p.signal_key:
            labels[entry.id] = p.signal_key
    return entries, labels


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def generate(scenario: Scenario, seed: int | None = None) -> tuple[IncidentDataset, GroundTruth]:
    seed = scenario.default_seed if seed is None else seed
    rng = random.Random(seed)

    deployments = _build_deployments(scenario, rng)
    version_at = _version_lookup(deployments)
    metrics = _build_metrics(scenario, rng)
    traces, span_logs, trace_labels = _build_traces(scenario, rng, version_at)
    planned_logs = _background_logs(scenario, rng) + span_logs + scenario.extra_logs(rng)
    logs, log_labels = _finalise_logs(planned_logs, scenario, version_at)

    dataset = IncidentDataset(
        scenario_id=scenario.scenario_id,
        seed=seed,
        window=TelemetryWindow(start=scenario.start, end=scenario.at(scenario.duration_minutes), resolution_seconds=60),
        incident=scenario.incident_report(),
        topology=build_topology(),
        deployments=deployments,
        logs=logs,
        metrics=metrics,
        traces=traces,
    )
    ground_truth = _ground_truth(scenario, seed, dataset, log_labels, trace_labels)
    return scenario.finalize(dataset, ground_truth)


def _ground_truth(scenario: Scenario, seed: int, ds: IncidentDataset, log_labels: dict, trace_labels: dict) -> GroundTruth:
    signals: dict[str, EvidenceSignal] = {}
    for s in scenario.signals():
        if s.key in signals:
            raise GenerationError(f"duplicate signal key {s.key!r}")
        signals[s.key] = s.model_copy(deep=True)

    for labels in (log_labels, trace_labels):
        for record_id, key in labels.items():
            if key not in signals:
                raise GenerationError(f"record {record_id} tagged with undeclared signal {key!r}")
            signals[key].record_ids.append(record_id)

    known = (
        {d.id for d in ds.deployments}
        | {m.id for m in ds.metrics}
        | {lg.id for lg in ds.logs}
        | {t.trace_id for t in ds.traces}
        | {f"{d.source}->{d.target}" for d in ds.topology.dependencies}
    )
    for s in signals.values():
        if not s.record_ids:
            raise GenerationError(f"signal {s.key!r} has no records")
        missing = [r for r in s.record_ids if r not in known]
        if missing:
            raise GenerationError(f"signal {s.key!r} references unknown records {missing[:5]}")

    return GroundTruth(scenario_id=scenario.scenario_id, seed=seed, onset=scenario.onset, signals=list(signals.values()))


__all__ = ["generate", "GenerationError", "deployment_id", "metric_id"]
