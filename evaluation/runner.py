"""Run a system over the scenarios, score every case and write the results."""

from __future__ import annotations

import json
import logging
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from backend.app.agents.config import AgentSettings
from backend.app.agents.graph import run_investigation
from backend.app.agents.llm import LLMClient
from backend.app.agents.pricing import PRICES, request_cost
from backend.app.database import IncidentRepository, init_schema, make_engine, session_factory
from backend.app.services import TelemetryStore
from evaluation.baseline import RuleBasedBaseline
from evaluation.evaluator import score_case, summarise
from evaluation.models import CaseScore, Diagnosis, Summary
from simulator import ALL_SCENARIOS, generate, get_scenario
from simulator.io import load_expected_diagnosis, load_incident_history
from simulator.models import ExpectedDiagnosis, GroundTruth, IncidentDataset

log = logging.getLogger("incidentiq.evaluation")

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = REPO_ROOT / "evaluation" / "scenarios"
RESULTS_DIR = REPO_ROOT / "evaluation" / "results"

class EvaluationError(RuntimeError):
    pass


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int) -> float | None:
    """Cost from run totals, at the short-prompt price. The agent's own per-request estimate is used when present."""
    cost = request_cost(model, max(0, input_tokens - cache_read - cache_write), output_tokens, 0, 0)
    if cost is None:
        return None
    price = PRICES[model]
    return round(cost + (cache_read * price.cache_read + cache_write * price.cache_write) / 1e6, 4)


def _cost(llm, read: int, write: int) -> float | None:
    u = llm.usage
    if getattr(u, "cost_usd", None):
        return round(u.cost_usd, 4)
    return estimate_cost(llm.model, u.input_tokens, u.output_tokens, read, write)


class System(Protocol):
    name: str
    model: str

    def diagnose(self, scenario_id: str, telemetry: TelemetryStore, repository: IncidentRepository) -> Diagnosis: ...


class AgentSystem:
    """The LangGraph investigation engine with a real model. Demo mode is refused: it reads the answer keys."""

    name = "agent"

    def __init__(self, settings: AgentSettings | None = None,
                 llm_factory: Callable[[AgentSettings], LLMClient] | None = None):
        self.settings = settings or AgentSettings.from_env()
        if llm_factory is None:
            from backend.app.agents.llm import AnthropicLLM

            llm_factory = AnthropicLLM
        self.llm_factory = llm_factory
        self.model = self.settings.model

    def diagnose(self, scenario_id: str, telemetry: TelemetryStore, repository: IncidentRepository) -> Diagnosis:
        started = time.monotonic()
        llm = self.llm_factory(self.settings)
        if getattr(llm, "model", "").startswith("demo"):
            raise EvaluationError("demo mode takes its conclusions from the answer keys and must never be scored")
        self.model = llm.model
        try:
            result = run_investigation(telemetry, repository, llm, self.settings)
        except Exception as exc:  # noqa: BLE001 - a failed run is scored as a failure, not a crash of the suite
            log.warning("%s: investigation failed: %s", scenario_id, exc)
            u = llm.usage
            return Diagnosis(
                scenario_id=scenario_id, system=self.name, model=llm.model, conclusion="error",
                error=f"{type(exc).__name__}: {exc}", llm_calls=u.calls, input_tokens=u.input_tokens,
                output_tokens=u.output_tokens, cache_read_tokens=getattr(u, "cache_read_tokens", 0),
                cache_write_tokens=getattr(u, "cache_write_tokens", 0),
                cost_usd=_cost(llm, getattr(u, "cache_read_tokens", 0), getattr(u, "cache_write_tokens", 0)),
                duration_seconds=round(time.monotonic() - started, 2))
        report, u = result.report, llm.usage
        pc = report.probable_cause
        read, write = getattr(u, "cache_read_tokens", 0), getattr(u, "cache_write_tokens", 0)
        return Diagnosis(
            scenario_id=scenario_id, system=self.name, model=llm.model, conclusion=report.conclusion,
            category=pc.category if pc else None, service=pc.service if pc else None,
            component=pc.component if pc else None, confidence=pc.confidence if pc else None,
            summary=report.summary, evidence_items=[e.record_ids for e in report.confirmed_evidence],
            tool_calls=report.stats.tool_calls, tool_errors=report.stats.tool_errors,
            tool_budget=report.stats.tool_budget, llm_calls=report.stats.llm_calls,
            input_tokens=u.input_tokens, output_tokens=u.output_tokens, cache_read_tokens=read,
            cache_write_tokens=write, cost_usd=_cost(llm, read, write),
            duration_seconds=round(time.monotonic() - started, 2), warnings=report.warnings)


class BaselineSystem(RuleBasedBaseline):
    pass


# --------------------------------------------------------------------------- #


@dataclass
class Case:
    scenario_id: str
    dataset: IncidentDataset
    truth: GroundTruth
    expected: ExpectedDiagnosis


def load_case(scenario_id: str, scenarios_dir: Path = SCENARIOS_DIR) -> Case:
    """The dataset and ground truth are regenerated (deterministic); the answer key is the committed file."""
    dataset, truth = generate(get_scenario(scenario_id))
    path = scenarios_dir / f"{scenario_id}.json"
    if not path.exists():
        raise EvaluationError(f"missing answer key {path}; run `python -m simulator export-expected`")
    return Case(scenario_id, dataset, truth, load_expected_diagnosis(path))


def select(ids: Iterable[str] | None = None, case_types: Iterable[str] | None = None,
           limit: int | None = None) -> list[str]:
    chosen = sorted(ids) if ids else sorted(ALL_SCENARIOS)
    unknown = [s for s in chosen if s not in ALL_SCENARIOS]
    if unknown:
        raise EvaluationError(f"unknown scenarios: {', '.join(unknown)}")
    if case_types:
        types = set(case_types)
        chosen = [s for s in chosen if get_scenario(s).expected_diagnosis().case_type in types]
    return chosen[:limit] if limit else chosen


def _repository(dataset: IncidentDataset, workdir: Path):
    engine = make_engine(f"sqlite:///{(workdir / f'{dataset.scenario_id}.db').as_posix()}")
    init_schema(engine)
    repo = IncidentRepository(session_factory(engine))
    repo.load_dataset(dataset)
    repo.load_incident_history(load_incident_history())
    return repo, engine


@dataclass
class RunResult:
    diagnoses: list[Diagnosis]
    scores: list[CaseScore]
    summary: Summary
    out_dir: Path
    stopped_early: str | None = None


def run(system: System, scenario_ids: list[str], out_dir: Path, budget_usd: float | None = None,
        progress: Callable[[str], None] = print) -> RunResult:
    """Evaluate ``system`` on ``scenario_ids``. Each case is written as soon as it is scored."""
    if getattr(system, "model", "").startswith("demo"):
        raise EvaluationError("demo mode takes its conclusions from the answer keys and must never be scored")
    out_dir.mkdir(parents=True, exist_ok=True)
    diagnoses: list[Diagnosis] = []
    scores: list[CaseScore] = []
    spent = 0.0
    stopped = None
    with tempfile.TemporaryDirectory(prefix="incidentiq-eval-") as tmp, \
            (out_dir / "cases.jsonl").open("w", encoding="utf-8") as cases_file:
        for i, sid in enumerate(scenario_ids, 1):
            if budget_usd is not None and spent >= budget_usd:
                stopped = f"stopped after {i - 1} scenarios: estimated spend ${spent:.2f} reached the ${budget_usd:.2f} budget"
                progress(stopped)
                break
            case = load_case(sid)
            repo, engine = _repository(case.dataset, Path(tmp))
            try:
                diagnosis = system.diagnose(sid, TelemetryStore(case.dataset), repo)
            finally:
                engine.dispose()  # Windows cannot delete an open SQLite file
            score = score_case(diagnosis, case.expected, case.truth)
            diagnoses.append(diagnosis)
            scores.append(score)
            spent += diagnosis.cost_usd or 0.0
            cases_file.write(json.dumps({"diagnosis": diagnosis.model_dump(mode="json"),
                                         "score": score.model_dump(mode="json")}) + "\n")
            cases_file.flush()
            verdict = "correct" if score.correct else ("FALSE" if score.false_conclusion else
                                                       ("error" if score.error else "missed"))
            cost = f" ${diagnosis.cost_usd:.2f}" if diagnosis.cost_usd is not None else ""
            progress(f"[{i}/{len(scenario_ids)}] {sid:32s} {score.case_type:15s} {diagnosis.conclusion:22s} "
                     f"{score.category or '-'} @ {score.service or '-'} -> {verdict} "
                     f"({diagnosis.tool_calls} tools, {diagnosis.duration_seconds:.1f}s{cost})")
    if not scores:
        raise EvaluationError(stopped or "no scenarios were evaluated")
    summary = summarise(system.name, system.model, scores).model_copy(update={
        "total_input_tokens": sum(d.input_tokens for d in diagnoses),
        "total_output_tokens": sum(d.output_tokens for d in diagnoses),
    })
    (out_dir / "summary.json").write_text(summary.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(summary, scores, stopped), encoding="utf-8")
    return RunResult(diagnoses, scores, summary, out_dir, stopped)


# --------------------------------------------------------------------------- #


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.0f}%"


def render_markdown(summary: Summary, scores: list[CaseScore], stopped: str | None = None) -> str:
    s = summary
    out = [f"# Evaluation: {s.system} ({s.model})", "",
           f"Run {s.created_at:%Y-%m-%d %H:%M} UTC on {s.scenarios} scenarios "
           f"({s.answerable} answerable, {s.inconclusive} inconclusive).", ""]
    if stopped:
        out += [f"**Partial run:** {stopped.rstrip('.')}.", ""]
    out += [
        "| Metric | Value |", "| --- | --- |",
        f"| Root-cause accuracy | {_pct(s.root_cause_accuracy)} |",
        f"| Accuracy on answerable cases | {_pct(s.accuracy_answerable)} |",
        f"| Correct abstention on inconclusive cases | {_pct(s.correct_abstention_rate)} |",
        f"| False conclusion rate | {_pct(s.false_conclusion_rate)} |",
        f"| Missed (no cause named, answerable) | {_pct(s.missed_rate)} |",
        f"| Evidence precision (signal level) | {_pct(s.mean_evidence_precision)} |",
        f"| Evidence recall (required signals) | {_pct(s.mean_evidence_recall)} |",
        f"| Cases citing a distractor | {_pct(s.distractor_citation_rate)} |",
        f"| Tool calls per investigation | {s.mean_tool_calls} |",
        f"| Tool calls per correct answer | {s.tool_calls_per_correct if s.tool_calls_per_correct is not None else 'n/a'} |",
        f"| Tool error rate | {_pct(s.tool_error_rate)} |",
        f"| Latency mean / median / p95 | {s.latency_mean_s}s / {s.latency_median_s}s / {s.latency_p95_s}s |",
    ]
    if s.total_cost_usd is not None:
        out.append(f"| Tokens in / out | {s.total_input_tokens:,} / {s.total_output_tokens:,} |")
        out.append(f"| Estimated cost | ${s.total_cost_usd:.2f} |")
    if s.errors:
        out.append(f"| Runs that failed | {s.errors} |")
    out += ["", "## By case type", "", "| Case type | Scenarios | Accuracy | False conclusions | Recall |",
            "| --- | --- | --- | --- | --- |"]
    for k, g in s.by_case_type.items():
        out.append(f"| {k} | {g['scenarios']} | {_pct(g['accuracy'])} | {_pct(g['false_conclusion_rate'])} | "
                   f"{_pct(g['evidence_recall'])} |")
    out += ["", "## By incident type", "", "| Incident type | Scenarios | Accuracy | False conclusions |",
            "| --- | --- | --- | --- |"]
    for k, g in s.by_incident_type.items():
        out.append(f"| {k} | {g['scenarios']} | {_pct(g['accuracy'])} | {_pct(g['false_conclusion_rate'])} |")
    out += ["", "## Cases", "", "| Scenario | Case | Expected | Answer | Result | Recall |", "| --- | --- | --- | --- | --- | --- |"]
    for c in scores:
        expected = ("no cause (inconclusive)" if c.expected_conclusion != "root_cause_identified"
                    else f"{c.expected_category} @ {c.expected_service}")
        answer = (f"{c.category} @ {c.service}" if c.committed else c.conclusion.replace("_", " "))
        result = "correct" if c.correct else ("false conclusion" if c.false_conclusion else
                                              ("error" if c.error else "missed"))
        out.append(f"| {c.scenario_id} | {c.case_type} | {expected} | {answer} | {result} | {_pct(c.evidence_recall)} |")
    return "\n".join(out) + "\n"


def default_out_dir(system: str, partial: bool) -> Path:
    """Full runs update evaluation/results/<system>/; subsets only go to the (git-ignored) runs folder."""
    if not partial:
        return RESULTS_DIR / system
    return RESULTS_DIR / "runs" / f"{system}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"


def combine(run_dirs: list[Path], out_dir: Path, note: str | None = None) -> RunResult:
    """Merge several partial runs of the same system into one result, re-scoring each saved diagnosis.

    Nothing is re-run: the diagnoses are the ones the runs recorded. A scenario that appears in more than one
    run keeps its latest diagnosis.
    """
    by_id: dict[str, Diagnosis] = {}
    for d in run_dirs:
        for line in (d / "cases.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                diagnosis = Diagnosis.model_validate(json.loads(line)["diagnosis"])
                by_id[diagnosis.scenario_id] = diagnosis
    if not by_id:
        raise EvaluationError("no cases found in the given runs")
    systems = {(d.system, d.model) for d in by_id.values()}
    if len(systems) != 1:
        raise EvaluationError(f"runs mix systems or models: {sorted(systems)}")
    diagnoses = [by_id[sid] for sid in sorted(by_id)]
    scores = []
    for d in diagnoses:
        case = load_case(d.scenario_id)
        scores.append(score_case(d, case.expected, case.truth))
    system, model = systems.pop()
    summary = summarise(system, model, scores).model_copy(update={
        "total_input_tokens": sum(d.input_tokens for d in diagnoses),
        "total_output_tokens": sum(d.output_tokens for d in diagnoses),
    })
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "cases.jsonl").open("w", encoding="utf-8") as f:
        for d, sc in zip(diagnoses, scores):
            f.write(json.dumps({"diagnosis": d.model_dump(mode="json"), "score": sc.model_dump(mode="json")}) + "\n")
    (out_dir / "summary.json").write_text(summary.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(summary, scores, note), encoding="utf-8")
    return RunResult(diagnoses, scores, summary, out_dir, note)

