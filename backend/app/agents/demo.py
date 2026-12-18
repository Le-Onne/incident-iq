"""Demo mode: a scripted investigator for running the dashboard without a Claude API key.

``DemoLLM`` stands in for Claude. It walks the same LangGraph workflow and makes
**real tool calls** against the simulated data, so the evidence it records cites
record ids that genuinely appeared in tool output and passes the engine's checks.

Its *reasoning* is not real: hypotheses and the conclusion come from the
scenario's answer key (``evaluation/scenarios``). Demo runs are labelled as such
everywhere and must never be used to measure the agent.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from pydantic import BaseModel

from backend.app.agents.executor import ScopedExecutor
from backend.app.agents.llm import LLMError, Usage
from backend.app.agents.schemas import (
    ActionDraft,
    EvidenceBatch,
    EvidenceFinding,
    HypothesisBatch,
    HypothesisDraft,
    HypothesisVerdict,
    InvestigationPlan,
    InvestigationRound,
    PlannedCheck,
    ReportDraft,
    RootCauseAnalysis,
    RuledOut,
    TimelineEvent,
)
from simulator.models import ExpectedDiagnosis, IncidentReport

DEMO_MODEL = "demo (scripted, no Claude calls)"
_EVIDENCE_LINE = re.compile(r"^- (E\d+) \[", re.MULTILINE)
_APPROVAL = re.compile(r"\s*\(requires human approval\)\.?$", re.IGNORECASE)


def _human(category: str) -> str:
    return category.replace("_", " ")


class DemoLLM:
    """Implements the ``LLMClient`` protocol with scripted reasoning and real tool calls."""

    def __init__(self, incident: IncidentReport, expected: ExpectedDiagnosis, delay: float = 0.0):
        self.incident = incident
        self.expected = expected
        self.delay = delay  # seconds to pause per step and per tool call, so progress is watchable
        self.model = DEMO_MODEL
        self.usage = Usage()
        self._timeline: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    def run(self, *, node: str, system: str, prompt: str, output: type[BaseModel],
            executor: ScopedExecutor | None = None) -> BaseModel:
        self.usage.calls += 1
        self._pause()
        handler = getattr(self, f"_{node}", None)
        if handler is None:
            raise LLMError(f"demo mode has no step for {node!r}")
        result = handler(prompt, executor)
        if not isinstance(result, output):
            raise LLMError(f"demo {node}: produced {type(result).__name__}, expected {output.__name__}")
        return result

    def _pause(self) -> None:
        if self.delay:
            time.sleep(self.delay)

    def _call(self, executor: ScopedExecutor | None, name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        if executor is None:
            raise LLMError("demo step needs tools")
        self._pause()
        content, is_error = executor.execute(name, args)
        return None if is_error else json.loads(content)

    @staticmethod
    def _evidence_ids(prompt: str) -> list[str]:
        return _EVIDENCE_LINE.findall(prompt)

    # ------------------------------------------------------------------ #
    def _planner(self, prompt: str, executor) -> InvestigationPlan:
        svc = self.incident.affected_service
        return InvestigationPlan(
            summary=f"{self.incident.title}. Build a cross-service timeline, then follow the errors to where they "
                    f"originate and test every change near the onset.",
            affected_service=svc,
            questions=["Which service changed first?", f"Where do the errors seen on {svc} originate?",
                       "What changed shortly before the onset, and does its timing really line up?"],
            checks=[PlannedCheck(tool="correlate_signals", purpose="what changed first, across all services"),
                    PlannedCheck(tool="search_logs", purpose="error and warning patterns"),
                    PlannedCheck(tool="get_traces", purpose="where failing requests originate"),
                    PlannedCheck(tool="get_deployments", purpose="changes in the window")])

    def _evidence_collector(self, prompt: str, executor) -> EvidenceBatch:
        findings: list[EvidenceFinding] = []
        corr = self._call(executor, "correlate_signals", {"log_patterns_per_service": 2}) or {"events": []}
        events = [e for e in corr["events"] if e["kind"] != "deployment"]
        if events:
            first = events[:4]
            self._timeline.extend(first)
            findings.append(EvidenceFinding(
                ref="N1", source="metrics" if first[0]["kind"] == "metric_shift" else "logs",
                service=first[0]["service"],
                observation="Earliest anomalies across services: " + "; ".join(
                    f"{e['at'][11:19]}Z {e['service']} {e['summary']}" for e in first),
                record_ids=[e["id"] for e in first]))

        logs = self._call(executor, "search_logs", {"min_level": "ERROR", "limit": 10})
        if logs and logs["patterns"]:
            top = logs["patterns"][0]
            findings.append(EvidenceFinding(
                ref="N2", source="logs", service=top["services"][0],
                observation=f"{logs['total_matches']} ERROR logs; most common ({top['count']}x, from "
                            f"{top['first_seen'][11:19]}Z): {top['pattern']}",
                record_ids=[top["example_id"], *[lg["id"] for lg in logs["logs"][:3]]]))

        traces = self._call(executor, "get_traces", {"status": "ERROR", "limit": 5, "include_spans": False})
        if traces and traces["total_matches"]:
            origin, count = next(iter(traces["error_origins"].items()))
            findings.append(EvidenceFinding(
                ref="N3", source="traces", service=origin.split(" ")[0],
                observation=f"{traces['total_matches']} failing traces; {count} originate in {origin}.",
                record_ids=[t["trace_id"] for t in traces["traces"]]))

        deploys = self._call(executor, "get_deployments", {"start": self.incident.detected_at.replace(
            hour=0, minute=0, second=0, microsecond=0).isoformat(), "limit": 5})
        if deploys and deploys["deployments"]:
            d = deploys["deployments"][0]
            findings.append(EvidenceFinding(
                ref="N4", source="deployments", service=d["service"],
                observation=f"Most recent deploy: {d['service']} {d['previous_version']} -> {d['version']} at "
                            f"{d['timestamp'][11:16]}Z ({d['change_summary']}).",
                record_ids=[d["id"]]))
        return EvidenceBatch(findings=findings, notes="Demo mode: scripted reasoning over real tool output.")

    def _hypothesis_generator(self, prompt: str, executor) -> HypothesisBatch:
        rc = self.expected.root_cause
        ids = self._evidence_ids(prompt)
        drafts = [HypothesisDraft(statement=rc.summary.split(". ")[0].rstrip(".") + ".", category=rc.category,
                                  service=rc.service, component=rc.component,
                                  rationale="Lines up with where the errors originate and when they started.",
                                  evidence_ids=ids[:3],
                                  tests=[f"Check {rc.service} metrics and logs around the onset"])]
        for wrong in self.expected.incorrect_conclusions[:3]:
            drafts.append(HypothesisDraft(
                statement=f"{_human(wrong.category).capitalize()} in {wrong.service}.", category=wrong.category,
                service=wrong.service, rationale="A plausible competing explanation that must be ruled out.",
                evidence_ids=[], tests=[f"Check {wrong.service} error rate and timing against the onset"]))
        return HypothesisBatch(hypotheses=drafts)

    def _investigator(self, prompt: str, executor) -> InvestigationRound:
        rc = self.expected.root_cause
        findings: list[EvidenceFinding] = []
        metrics = self._call(executor, "get_metrics", {"service": rc.service})
        if metrics:
            moved = sorted((s for s in metrics["series"] if s.get("largest_shift")
                            and abs(s["largest_shift"].get("shift_sigma") or 0) >= 3),
                           key=lambda s: -abs(s["largest_shift"]["shift_sigma"]))[:3]
            if moved:
                findings.append(EvidenceFinding(
                    ref="N1", source="metrics", service=rc.service,
                    observation="; ".join(f"{s['name']} {s['largest_shift']['before_mean']} -> "
                                          f"{s['largest_shift']['after_mean']} {s['unit']} at "
                                          f"{s['largest_shift']['at'][11:16]}Z" for s in moved),
                    record_ids=[s["id"] for s in moved]))
        logs = self._call(executor, "search_logs", {"service": rc.service, "min_level": "WARN", "limit": 5})
        if logs and logs["patterns"]:
            pats = logs["patterns"][:2]
            findings.append(EvidenceFinding(
                ref="N2", source="logs", service=rc.service,
                observation="; ".join(f"{p['count']}x {p['pattern']}" for p in pats),
                record_ids=[p["example_id"] for p in pats]))

        verdicts = [HypothesisVerdict(hypothesis_id="H1", status="supported", confidence=0.9,
                                      supporting=[f.ref for f in findings] + self._evidence_ids(prompt)[:2],
                                      contradicting=[], reasoning="Timing, location and mechanism all line up.")]
        for i, wrong in enumerate(self.expected.incorrect_conclusions[:3], start=2):
            ref = f"N{len(findings) + 1}"
            other = self._call(executor, "get_metrics", {"service": wrong.service})
            if other and other["series"]:
                s = next((x for x in other["series"] if x["name"] == "error_rate"), other["series"][0])
                findings.append(EvidenceFinding(
                    ref=ref, source="metrics", service=wrong.service,
                    observation=f"{wrong.service} {s['name']} mean {s['stats']['mean']} {s['unit']} "
                                f"(max {s['stats']['max']}).",
                    record_ids=[s["id"]]))
            verdicts.append(HypothesisVerdict(hypothesis_id=f"H{i}", status="refuted", confidence=0.05,
                                              supporting=[], contradicting=[ref] if other else [],
                                              reasoning=wrong.why_wrong))
        return InvestigationRound(findings=findings, verdicts=verdicts)

    def _root_cause_analyzer(self, prompt: str, executor) -> RootCauseAnalysis:
        rc = self.expected.root_cause
        ids = self._evidence_ids(prompt)
        chain = [s.strip().rstrip(".") for s in rc.summary.split(". ") if s.strip()]
        return RootCauseAnalysis(
            conclusion="root_cause_identified", hypothesis_id="H1", category=rc.category, service=rc.service,
            component=rc.component, summary=rc.summary, confidence=0.9, causal_chain=chain, evidence_ids=ids,
            ruled_out=[RuledOut(hypothesis_id=f"H{i}", reason=w.why_wrong, evidence_ids=[])
                       for i, w in enumerate(self.expected.incorrect_conclusions[:3], start=2)],
            gaps=list(self.expected.contributing_factors[:1]))

    def _report_generator(self, prompt: str, executor) -> ReportDraft:
        ids = self._evidence_ids(prompt)
        timeline = [TimelineEvent(time=e["at"], event=f"{e['service']}: {e['summary']}", evidence_ids=ids[:1])
                    for e in self._timeline]
        timeline.append(TimelineEvent(time=self.incident.detected_at, event="Incident detected and paged",
                                      evidence_ids=[]))
        return ReportDraft(
            summary=f"{self.expected.root_cause.summary} (Demo mode: the conclusion comes from the scenario's "
                    f"answer key; the evidence comes from real tool calls.)",
            confirmed_evidence_ids=ids,
            timeline=sorted(timeline, key=lambda t: t.time),
            recommended_actions=[ActionDraft(action=_APPROVAL.sub("", a), rationale="From the investigation.")
                                 for a in self.expected.recommended_actions],
            unverified_notes=[])
