"""Graph nodes: planner, evidence collector, hypothesis generator, investigator, root cause analyzer, reporter.

Each node asks the LLM for a structured answer, then the code (not the model)
assigns ids, checks every cited record against what the tools actually
returned, and records anything it had to correct as a warning.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from backend.app.agents import prompts
from backend.app.agents.config import AgentSettings
from backend.app.agents.executor import ToolExecutor
from backend.app.agents.llm import LLMAPIError, LLMBudgetExceeded, LLMClient, LLMError
from backend.app.agents.report import build_report
from backend.app.agents.schemas import (
    Evidence,
    EvidenceBatch,
    EvidenceFinding,
    Hypothesis,
    HypothesisBatch,
    InvestigationPlan,
    InvestigationRound,
    ReportDraft,
    RootCauseAnalysis,
)
from backend.app.agents.state import InvestigationState

log = logging.getLogger("incidentiq.agent")


@dataclass
class Deps:
    llm: LLMClient
    executor: ToolExecutor
    settings: AgentSettings
    started: float = field(default_factory=time.monotonic)


def _step_failed(node: str, exc: Exception) -> str:
    log.warning("[%s] step failed: %s", node, exc)
    return f"step failed: {node}: {exc}"


def _recoverable(exc: Exception) -> bool:
    """A bad answer from the model (schema, refusal, length) degrades the run; an API failure or the
    spending cap stops it."""
    return isinstance(exc, LLMError) and not isinstance(exc, (LLMAPIError, LLMBudgetExceeded))


def _incident(state: InvestigationState) -> str:
    return prompts.incident_block(state.incident, state.window, state.services)


def add_findings(state: InvestigationState, findings: list[EvidenceFinding], seen_ids: set[str], node: str
                 ) -> tuple[list[Evidence], dict[str, str], list[str]]:
    """Turn model findings into numbered evidence. Returns (evidence, ref -> E id, warnings)."""
    evidence = list(state.evidence)
    refs: dict[str, str] = {}
    warnings: list[str] = []
    for f in findings:
        eid = f"E{len(evidence) + 1}"
        ids = list(dict.fromkeys(f.record_ids))
        verified = [r for r in ids if r in seen_ids]
        unverified = [r for r in ids if r not in seen_ids]
        if unverified:
            warnings.append(f"{eid}: cited record ids never returned by a tool: {', '.join(unverified[:5])}")
        evidence.append(Evidence(id=eid, source=f.source, service=f.service, observation=f.observation,
                                 record_ids=verified, unverified_record_ids=unverified, collected_by=node,
                                 iteration=state.iteration))
        if f.ref:
            refs[f.ref] = eid
    return evidence, refs, warnings


def resolve_ids(cited: list[str], refs: dict[str, str], known: set[str]) -> tuple[list[str], list[str]]:
    """Map N# refs to E# ids and drop ids that do not exist. Returns (valid, invalid)."""
    valid, invalid = [], []
    for c in cited:
        eid = refs.get(c, c)
        if eid in known:
            if eid not in valid:
                valid.append(eid)
        else:
            invalid.append(c)
    return valid, invalid


class Nodes:
    def __init__(self, deps: Deps):
        self.d = deps

    # ------------------------------------------------------------------ #
    def plan(self, state: InvestigationState) -> dict[str, Any]:
        plan = self.d.llm.run(node="planner", system=prompts.SYSTEM, output=InvestigationPlan,
                              prompt=prompts.planner(_incident(state), list(self.d.executor.tools)))
        log.info("[planner] %s", plan.summary)
        return {"plan": plan}

    # ------------------------------------------------------------------ #
    def collect(self, state: InvestigationState) -> dict[str, Any]:
        scoped = self.d.executor.scoped("evidence_collector", self.d.settings.collector_tool_calls)
        batch = self.d.llm.run(node="evidence_collector", system=prompts.SYSTEM, output=EvidenceBatch,
                               executor=scoped,
                               prompt=prompts.collector(_incident(state), prompts.plan_block(state.plan),
                                                        scoped.remaining))
        evidence, _, warnings = add_findings(state, batch.findings, self.d.executor.seen_ids, "evidence_collector")
        log.info("[evidence_collector] %d findings from %d tool calls", len(batch.findings), scoped.used)
        return {"evidence": evidence, "warnings": state.warnings + warnings}

    # ------------------------------------------------------------------ #
    def generate(self, state: InvestigationState) -> dict[str, Any]:
        try:
            batch = self.d.llm.run(node="hypothesis_generator", system=prompts.SYSTEM, output=HypothesisBatch,
                                   prompt=prompts.generator(_incident(state), prompts.evidence_block(state.evidence),
                                                            prompts.hypotheses_block(state.hypotheses)))
        except Exception as exc:
            if not _recoverable(exc):
                raise
            # Ends the hypothesis loop: the analyzer works with what exists.
            return {"iteration": self.d.settings.max_iterations,
                    "warnings": state.warnings + [_step_failed("hypothesis_generator", exc)]}
        known = {e.id for e in state.evidence}
        hypotheses = list(state.hypotheses)
        existing = {h.statement.strip().lower() for h in hypotheses}
        for draft in batch.hypotheses[:4]:
            if draft.statement.strip().lower() in existing:
                continue
            hid = f"H{len(hypotheses) + 1}"
            hypotheses.append(Hypothesis(id=hid, statement=draft.statement, category=draft.category,
                                         service=draft.service, component=draft.component,
                                         rationale=draft.rationale, tests=draft.tests,
                                         supporting_evidence=[e for e in draft.evidence_ids if e in known],
                                         created_in_iteration=state.iteration))
            log.info("[hypothesis_generator] %s %s", hid, draft.statement)
        return {"hypotheses": hypotheses}

    # ------------------------------------------------------------------ #
    def investigate(self, state: InvestigationState) -> dict[str, Any]:
        targets = state.open_hypotheses()
        target_ids = [h.id for h in targets]
        scoped = self.d.executor.scoped(f"investigator#{state.iteration + 1}",
                                        self.d.settings.investigator_tool_calls)
        try:
            result = self.d.llm.run(
                node="investigator", system=prompts.SYSTEM, output=InvestigationRound, executor=scoped,
                prompt=prompts.investigator(_incident(state), prompts.evidence_block(state.evidence),
                                            prompts.hypotheses_block(state.hypotheses), target_ids, scoped.remaining,
                                            prompts.gaps_block(self.d.executor.data_gaps)))
        except Exception as exc:
            if not _recoverable(exc):
                raise
            return {"iteration": state.iteration + 1,
                    "warnings": state.warnings + [_step_failed("investigator", exc)]}
        evidence, refs, warnings = add_findings(state, result.findings, self.d.executor.seen_ids,
                                                f"investigator#{state.iteration + 1}")
        known = {e.id for e in evidence}
        verified = {e.id for e in evidence if e.verified}

        by_id = {h.id: h.model_copy(deep=True) for h in state.hypotheses}
        judged = set()
        for v in result.verdicts:
            h = by_id.get(v.hypothesis_id)
            if h is None or v.hypothesis_id not in target_ids:
                warnings.append(f"verdict for unknown or untargeted hypothesis {v.hypothesis_id!r} ignored")
                continue
            supporting, bad_s = resolve_ids(v.supporting, refs, known)
            contradicting, bad_c = resolve_ids(v.contradicting, refs, known)
            if bad_s or bad_c:
                warnings.append(f"{h.id}: dropped citations to unknown evidence {', '.join(bad_s + bad_c)}")
            status, confidence = v.status, v.confidence
            if status == "supported" and not any(e in verified for e in supporting):
                warnings.append(f"{h.id}: marked supported without verified evidence; downgraded to inconclusive")
                status, confidence = "inconclusive", min(confidence, 0.5)
            h.status, h.confidence, h.reasoning = status, confidence, v.reasoning
            h.supporting_evidence = list(dict.fromkeys(h.supporting_evidence + supporting))
            h.contradicting_evidence = list(dict.fromkeys(h.contradicting_evidence + contradicting))
            judged.add(h.id)
            log.info("[investigator] %s -> %s (%.2f)", h.id, status, confidence)
        missing = [t for t in target_ids if t not in judged]
        if missing:
            warnings.append(f"no verdict returned for {', '.join(missing)}")
        return {"evidence": evidence, "hypotheses": [by_id[h.id] for h in state.hypotheses],
                "iteration": state.iteration + 1, "warnings": state.warnings + warnings}

    # ------------------------------------------------------------------ #
    def analyze(self, state: InvestigationState) -> dict[str, Any]:
        try:
            analysis = self.d.llm.run(
                node="root_cause_analyzer", system=prompts.SYSTEM, output=RootCauseAnalysis,
                prompt=prompts.analyzer(_incident(state), prompts.evidence_block(state.evidence),
                                        prompts.hypotheses_block(state.hypotheses),
                                        prompts.gaps_block(self.d.executor.data_gaps)))
        except Exception as exc:
            if not _recoverable(exc):
                raise
            warning = _step_failed("root_cause_analyzer", exc)
            analysis = RootCauseAnalysis(conclusion="insufficient_evidence", confidence=0.0, causal_chain=[],
                                         evidence_ids=[], ruled_out=[], gaps=["The root cause analysis step failed."])
            return {"analysis": analysis, "warnings": state.warnings + [warning]}
        log.info("[root_cause_analyzer] %s: %s", analysis.conclusion, analysis.summary or "-")
        return {"analysis": analysis}

    # ------------------------------------------------------------------ #
    def report(self, state: InvestigationState) -> dict[str, Any]:
        assert state.analysis is not None
        try:
            draft = self.d.llm.run(node="report_generator", system=prompts.SYSTEM, output=ReportDraft,
                                   prompt=prompts.reporter(_incident(state), prompts.evidence_block(state.evidence),
                                                           prompts.hypotheses_block(state.hypotheses),
                                                           state.analysis.model_dump_json(indent=2)))
        except Exception as exc:
            if not _recoverable(exc):
                raise
            # The conclusion stands on the analysis; only the write-up is missing.
            state = state.model_copy(update={"warnings": state.warnings + [_step_failed("report_generator", exc)]})
            a = state.analysis
            draft = ReportDraft(summary=a.summary or "The report step failed; see the analysis and evidence.",
                                confirmed_evidence_ids=a.evidence_ids, timeline=[], recommended_actions=[],
                                unverified_notes=[])
        report = build_report(state, draft, self.d)
        return {"report": report}

    # ------------------------------------------------------------------ #
    # Routing
    # ------------------------------------------------------------------ #
    def after_generate(self, state: InvestigationState) -> str:
        if not state.open_hypotheses():
            return "analyze"
        if state.iteration >= self.d.settings.max_iterations or self.d.executor.remaining == 0:
            return "analyze"
        return "investigate"

    def after_investigate(self, state: InvestigationState) -> str:
        threshold = self.d.settings.confidence_threshold
        if any(h.status == "supported" and h.confidence >= threshold for h in state.hypotheses):
            return "analyze"
        if state.iteration >= self.d.settings.max_iterations or self.d.executor.remaining == 0:
            return "analyze"
        if not state.open_hypotheses():
            return "generate"
        return "investigate"
