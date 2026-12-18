"""Incidents and investigations held by the API, and the background runner that streams progress.

State lives in memory (this is a single-process demo service); deployments,
topology and incident history live in the relational store, as everywhere else.
"""

from __future__ import annotations

import itertools
import logging
import os
import tempfile
import threading
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from backend.app.agents.config import AgentSettings
from backend.app.agents.demo import DemoLLM
from backend.app.agents.graph import run_investigation
from backend.app.agents.schemas import Evidence, Hypothesis, InvestigationPlan, RootCauseAnalysis, ToolCallRecord
from backend.app.agents.state import InvestigationState
from backend.app.api.models import (
    ApiEvent,
    IncidentDetail,
    IncidentSummary,
    InvestigationView,
    RunMode,
    ScenarioInfo,
)
from backend.app.database import IncidentRepository, init_schema, make_engine, session_factory
from backend.app.services import TelemetryStore, metrics_backend, traces_backend
from backend.app.tools import ToolContext, build_tools
from simulator import SCENARIOS, generate, get_scenario
from simulator.io import load_incident_history
from simulator.models import IncidentDataset

log = logging.getLogger(__name__)

STEP_LABELS = {
    "planner": "Planning the investigation",
    "evidence_collector": "Collecting evidence",
    "hypothesis_generator": "Generating hypotheses",
    "investigator": "Testing hypotheses",
    "root_cause_analyzer": "Analysing the root cause",
    "report_generator": "Writing the report",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def live_available() -> bool:
    """A Claude API key is configured (``ant auth login`` sessions are not detected, so use mode=live for those)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


@dataclass
class ApiSettings:
    mode: Literal["auto", "demo", "live"] = "auto"
    demo_delay: float = 0.8  # seconds per demo step / tool call, so the dashboard can show progress
    preload: bool = True  # run one demo investigation at startup so the dashboard is not empty
    database_url: str | None = None  # default: a throwaway SQLite file

    @classmethod
    def from_env(cls) -> ApiSettings:
        return cls(mode=os.environ.get("INCIDENTIQ_MODE", "auto").lower(),  # type: ignore[arg-type]
                   demo_delay=float(os.environ.get("INCIDENTIQ_DEMO_DELAY", "0.8")),
                   preload=os.environ.get("INCIDENTIQ_PRELOAD", "1") not in ("0", "false", "no"),
                   database_url=os.environ.get("INCIDENTIQ_API_DATABASE_URL"))

    def default_mode(self) -> RunMode:
        if self.mode == "live" or (self.mode == "auto" and live_available()):
            return "live"
        return "demo"


# --------------------------------------------------------------------------- #
# Runs
# --------------------------------------------------------------------------- #


@dataclass
class Run:
    id: str
    incident_id: str
    mode: RunMode
    model: str
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    created_at: datetime = field(default_factory=_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    current_step: str | None = None
    error: str | None = None
    plan: InvestigationPlan | None = None
    evidence: list[Evidence] = field(default_factory=list)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    analysis: RootCauseAnalysis | None = None
    report: Any = None
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    events: list[ApiEvent] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def done(self) -> bool:
        return self.status in ("completed", "failed")

    def emit(self, type_: str, message: str, node: str | None = None, data: dict[str, Any] | None = None) -> None:
        with self.lock:
            self.events.append(ApiEvent(seq=len(self.events) + 1, at=_now(), type=type_, node=node,
                                        message=message, data=data or {}))

    def events_after(self, seq: int) -> tuple[list[ApiEvent], bool]:
        with self.lock:
            return list(self.events[seq:]), self.done

    def view(self, include_events: bool = True) -> InvestigationView:
        with self.lock:
            return InvestigationView(
                id=self.id, incident_id=self.incident_id, mode=self.mode, model=self.model, status=self.status,
                created_at=self.created_at, started_at=self.started_at, finished_at=self.finished_at,
                current_step=self.current_step, error=self.error, plan=self.plan, evidence=list(self.evidence),
                hypotheses=list(self.hypotheses), analysis=self.analysis, report=self.report,
                tool_calls=list(self.tool_calls), events=list(self.events) if include_events else [],
            )


class _Observer:
    """Turns engine callbacks into dashboard events and keeps the run's snapshot current."""

    def __init__(self, run: Run):
        self.run = run

    def __call__(self, kind: str, payload: dict[str, Any]) -> None:
        run = self.run
        if kind == "step_started":
            node = payload["node"]
            with run.lock:
                run.current_step = node
            label = STEP_LABELS.get(node, node)
            if node == "investigator":
                label += f" (round {payload['iteration'] + 1})"
            run.emit("step_started", label, node=node)
        elif kind == "tool_call":
            rec: ToolCallRecord = payload["record"]
            with run.lock:
                run.tool_calls.append(rec)
            detail = rec.summary if rec.ok else f"error: {rec.error}"
            run.emit("tool_call", f"{rec.tool}({_args(rec.arguments)})" + (f" -> {detail}" if detail else ""),
                     node=rec.node, data={"record": rec.model_dump(mode="json")})
        elif kind == "step_finished":
            self._diff(payload["node"], payload["state"])

    def _diff(self, node: str, state: InvestigationState) -> None:
        run = self.run
        with run.lock:
            known_evidence = {e.id for e in run.evidence}
            before = {h.id: (h.status, round(h.confidence, 2)) for h in run.hypotheses}
            had_plan, had_analysis = run.plan is not None, run.analysis is not None
            run.plan, run.analysis, run.report = state.plan, state.analysis, state.report
            run.evidence, run.hypotheses = list(state.evidence), list(state.hypotheses)
        if state.plan is not None and not had_plan:
            run.emit("plan", state.plan.summary, node=node, data={"plan": state.plan.model_dump(mode="json")})
        for e in state.evidence:
            if e.id not in known_evidence:
                run.emit("evidence", f"{e.id} [{e.source}] {e.service}: {e.observation}", node=node,
                         data={"evidence": e.model_dump(mode="json")})
        for h in state.hypotheses:
            prev = before.get(h.id)
            if prev is None:
                run.emit("hypothesis", f"{h.id} proposed: {h.statement}", node=node,
                         data={"hypothesis": h.model_dump(mode="json")})
            elif prev != (h.status, round(h.confidence, 2)):
                run.emit("hypothesis", f"{h.id} {h.status} (confidence {h.confidence:.2f}): {h.reasoning}",
                         node=node, data={"hypothesis": h.model_dump(mode="json")})
        if state.analysis is not None and not had_analysis:
            a = state.analysis
            text = a.summary or "No single cause is supported by the evidence."
            run.emit("analysis", f"{a.conclusion.replace('_', ' ')}: {text}", node=node,
                     data={"analysis": a.model_dump(mode="json")})
        run.emit("step_finished", f"{STEP_LABELS.get(node, node)}: done", node=node)


def _args(arguments: dict[str, Any]) -> str:
    parts = [f"{k}={v!r}" for k, v in arguments.items()]
    text = ", ".join(parts)
    return text if len(text) <= 120 else text[:117] + "..."


# --------------------------------------------------------------------------- #
# Incidents
# --------------------------------------------------------------------------- #


@dataclass
class Incident:
    id: str
    scenario_id: str
    seed: int
    dataset: IncidentDataset
    notes: str
    submitted_at: datetime
    runs: list[Run] = field(default_factory=list)

    @property
    def latest(self) -> Run | None:
        return self.runs[-1] if self.runs else None

    @property
    def status(self) -> str:
        run = self.latest
        if run is None:
            return "open"
        return {"queued": "investigating", "running": "investigating", "completed": "diagnosed",
                "failed": "failed"}[run.status]

    def summary(self) -> IncidentSummary:
        inc, run = self.dataset.incident, self.latest
        conclusion = run.report.conclusion if run and run.report else None
        cause = run.report.probable_cause.summary if run and run.report and run.report.probable_cause else None
        return IncidentSummary(
            id=self.id, reference=inc.id, scenario_id=self.scenario_id, title=inc.title, severity=inc.severity,
            affected_service=inc.affected_service, detected_at=inc.detected_at, submitted_at=self.submitted_at,
            status=self.status, latest_investigation_id=run.id if run else None,
            investigation_status=run.status if run else None, mode=run.mode if run else None,
            conclusion=conclusion, probable_cause=cause)


class IncidentService:
    def __init__(self, settings: ApiSettings | None = None, agent_settings: AgentSettings | None = None):
        self.settings = settings or ApiSettings()
        self.agent_settings = agent_settings or AgentSettings.from_env()
        self._lock = threading.Lock()
        self._incidents: dict[str, Incident] = {}
        self._runs: dict[str, Run] = {}
        self._ids = itertools.count(1)
        self._run_ids = itertools.count(1)
        self._datasets: dict[tuple[str, int], IncidentDataset] = {}
        self._tmp: tempfile.TemporaryDirectory | None = None
        url = self.settings.database_url
        if not url:
            self._tmp = tempfile.TemporaryDirectory(prefix="incidentiq-api-")
            url = f"sqlite:///{(Path(self._tmp.name) / 'api.db').as_posix()}"
        self.engine = make_engine(url)
        init_schema(self.engine)
        self.repository = IncidentRepository(session_factory(self.engine))
        loaded = set(self.repository.dataset_ids())
        for sid in sorted(SCENARIOS):
            if sid not in loaded:
                self.repository.load_dataset(self._dataset(sid, None))
        if not self.repository.list_incident_history():
            self.repository.load_incident_history(load_incident_history())

    def close(self) -> None:
        self.engine.dispose()
        if self._tmp is not None:
            self._tmp.cleanup()

    # ------------------------------------------------------------------ #
    def _dataset(self, scenario_id: str, seed: int | None) -> IncidentDataset:
        scenario = get_scenario(scenario_id)
        key = (scenario_id, scenario.default_seed if seed is None else seed)
        if key not in self._datasets:
            self._datasets[key] = generate(scenario, seed=key[1])[0]
        return self._datasets[key]

    def scenarios(self) -> list[ScenarioInfo]:
        out = []
        for sid in sorted(SCENARIOS):
            s = get_scenario(sid)
            inc = s.incident_report()
            out.append(ScenarioInfo(id=sid, incident_type=s.incident_type, difficulty=s.difficulty, title=inc.title,
                                    description=inc.description, severity=inc.severity,
                                    affected_service=inc.affected_service, default_seed=s.default_seed))
        return out

    def submit(self, scenario_id: str, notes: str = "") -> Incident:
        if scenario_id not in SCENARIOS:
            raise KeyError(scenario_id)
        dataset = self._dataset(scenario_id, None)  # the incident store holds each scenario's default seed
        with self._lock:
            incident = Incident(id=f"inc-{next(self._ids):04d}", scenario_id=scenario_id, seed=dataset.seed,
                                dataset=dataset, notes=notes, submitted_at=_now())
            self._incidents[incident.id] = incident
        return incident

    def incidents(self) -> list[Incident]:
        with self._lock:
            return sorted(self._incidents.values(), key=lambda i: i.submitted_at, reverse=True)

    def incident(self, incident_id: str) -> Incident:
        with self._lock:
            return self._incidents[incident_id]

    def detail(self, incident: Incident) -> IncidentDetail:
        return IncidentDetail(**incident.summary().model_dump(), description=incident.dataset.incident.description,
                              symptoms=incident.dataset.incident.symptoms, notes=incident.notes,
                              window_start=incident.dataset.window.start, window_end=incident.dataset.window.end,
                              investigation_ids=[r.id for r in incident.runs])

    def run(self, run_id: str) -> Run:
        with self._lock:
            return self._runs[run_id]

    def telemetry(self, incident: Incident) -> TelemetryStore:
        return TelemetryStore(incident.dataset, metrics_backend=metrics_backend(), traces_backend=traces_backend())

    def tools(self, incident: Incident):
        return build_tools(ToolContext(self.telemetry(incident), self.repository))

    # ------------------------------------------------------------------ #
    def start(self, incident: Incident, mode: RunMode | None = None, wait: bool = False) -> Run:
        mode = mode or self.settings.default_mode()
        if mode == "live" and self.settings.mode == "demo":
            raise ValueError("the API runs in demo mode; restart it with --mode live or auto to use Claude")
        if incident.latest and not incident.latest.done:
            raise RuntimeError("an investigation is already running for this incident")
        model = self.agent_settings.model if mode == "live" else "demo"
        run = Run(id=f"run-{next(self._run_ids):04d}", incident_id=incident.id, mode=mode, model=model)
        with self._lock:
            incident.runs.append(run)
            self._runs[run.id] = run
        run.emit("queued", f"Investigation queued ({'Claude ' + model if mode == 'live' else 'demo mode'})")
        if wait:
            self._execute(incident, run)
        else:
            threading.Thread(target=self._execute, args=(incident, run), daemon=True, name=run.id).start()
        return run

    def _llm(self, incident: Incident, mode: RunMode, delay: float):
        if mode == "demo":
            expected = get_scenario(incident.scenario_id).expected_diagnosis()
            return DemoLLM(incident.dataset.incident, expected, delay=delay)
        from backend.app.agents.llm import AnthropicLLM

        return AnthropicLLM(self.agent_settings)

    def _execute(self, incident: Incident, run: Run, delay: float | None = None) -> None:
        delay = self.settings.demo_delay if delay is None else delay
        with run.lock:
            run.status, run.started_at = "running", _now()
        run.emit("started", f"Investigating {incident.dataset.incident.id}: {incident.dataset.incident.title}")
        try:
            llm = self._llm(incident, run.mode, delay)
            run.model = getattr(llm, "model", run.model)
            result = run_investigation(self.telemetry(incident), self.repository, llm, self.agent_settings,
                                       observer=_Observer(run))
        except Exception as exc:  # noqa: BLE001 - any failure must reach the dashboard
            log.warning("investigation %s failed: %s", run.id, traceback.format_exc())
            message = str(exc) or type(exc).__name__
            if "authentication" in message.lower() or type(exc).__name__ == "AuthenticationError":
                message = "No valid Claude API key. Set ANTHROPIC_API_KEY in .env, or use demo mode."
            with run.lock:
                run.status, run.error, run.finished_at, run.current_step = "failed", message, _now(), None
            run.emit("failed", f"Investigation failed: {message}")
            return
        with run.lock:
            run.report, run.tool_calls = result.report, list(result.tool_calls)
            run.evidence, run.hypotheses = list(result.state.evidence), list(result.state.hypotheses)
            run.status, run.finished_at, run.current_step = "completed", _now(), None
        rep = result.report
        run.emit("report", f"Report ready: {rep.conclusion.replace('_', ' ')}", data={"conclusion": rep.conclusion})
        run.emit("completed", f"Investigation completed in {rep.stats.duration_seconds:.0f}s with "
                              f"{rep.stats.tool_calls} tool calls")

    def preload(self) -> None:
        """One finished demo investigation, so a fresh dashboard has something to show."""
        incident = self.submit("db_connection_exhaustion_001", notes="Sample incident loaded at startup.")
        run = Run(id=f"run-{next(self._run_ids):04d}", incident_id=incident.id, mode="demo", model="demo")
        with self._lock:
            incident.runs.append(run)
            self._runs[run.id] = run
        run.emit("queued", "Investigation queued (demo mode)")
        self._execute(incident, run, delay=0.0)
