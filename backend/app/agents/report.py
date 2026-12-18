"""Assemble the final report from the model's draft, enforcing the evidence rules in code.

* Confirmed evidence must be backed by record ids that appeared in tool output.
* A probable cause must cite verified evidence, or the conclusion becomes
  ``insufficient_evidence``.
* ``root_cause_identified`` needs confidence at the threshold and at least two
  verified pieces of evidence; otherwise it is reported as ``probable_cause``.
* A conclusion that rests on a hypothesis the investigation refuted becomes
  ``insufficient_evidence``.
* ``root_cause_identified`` is also downgraded to ``probable_cause`` when another
  hypothesis that was not ruled out is nearly as well supported, or when queries
  found no data and all the cause's evidence comes from a single source.
* Queries that found no data are listed among the evidence gaps.
* Every recommended action requires human approval.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from backend.app.agents.schemas import (
    CitedEvidence,
    InvestigationReport,
    InvestigationStats,
    ProbableCause,
    RecommendedAction,
    ReportDraft,
    RuledOutHypothesis,
    TimelineEvent,
    UnverifiedHypothesis,
)
from backend.app.agents.state import InvestigationState

if TYPE_CHECKING:
    from backend.app.agents.nodes import Deps

MIN_EVIDENCE_FOR_IDENTIFIED = 2
COMPETING_MARGIN = 0.15  # another live hypothesis this close in confidence means the cause is not singled out


def build_report(state: InvestigationState, draft: ReportDraft, deps: Deps) -> InvestigationReport:
    analysis = state.analysis
    assert analysis is not None
    warnings = list(state.warnings)
    evidence = {e.id: e for e in state.evidence}
    verified = {e.id for e in state.evidence if e.verified}
    hypotheses = {h.id: h for h in state.hypotheses}

    def keep_verified(ids: list[str], where: str) -> list[str]:
        out = [i for i in dict.fromkeys(ids) if i in verified]
        dropped = [i for i in ids if i not in verified]
        if dropped:
            warnings.append(f"{where}: dropped citations to unknown or unverified evidence {', '.join(dropped)}")
        return out

    # ---- conclusion and probable cause ----------------------------------
    conclusion = analysis.conclusion
    cause_ids = keep_verified(analysis.evidence_ids, "root cause")
    probable_cause = None
    if conclusion != "insufficient_evidence":
        if not (analysis.category and analysis.service and analysis.summary):
            warnings.append("root cause analysis named no category/service/summary; treated as insufficient evidence")
            conclusion = "insufficient_evidence"
        elif not cause_ids:
            warnings.append("root cause cited no verified evidence; treated as insufficient evidence")
            conclusion = "insufficient_evidence"
        else:
            if conclusion == "root_cause_identified" and (
                    analysis.confidence < deps.settings.confidence_threshold
                    or len(cause_ids) < MIN_EVIDENCE_FOR_IDENTIFIED):
                warnings.append("root_cause_identified downgraded to probable_cause: confidence or evidence "
                                "below the bar")
                conclusion = "probable_cause"
            hid = analysis.hypothesis_id if analysis.hypothesis_id in hypotheses else None
            chosen_h = hypotheses.get(hid) if hid else None
            if chosen_h is not None and chosen_h.status == "refuted":
                warnings.append(f"conclusion rests on {hid}, which the investigation refuted; treated as "
                                "insufficient evidence")
                conclusion = "insufficient_evidence"
            ruled = {r.hypothesis_id for r in analysis.ruled_out}
            rivals = [h for h in state.hypotheses
                      if h.id != hid and h.id not in ruled and h.status in ("supported", "inconclusive")
                      and h.confidence >= max(0.5, analysis.confidence - COMPETING_MARGIN)
                      and (h.category, h.service) != (analysis.category, analysis.service)]
            if conclusion == "root_cause_identified" and rivals:
                warnings.append("root_cause_identified downgraded to probable_cause: "
                                f"{', '.join(h.id for h in rivals)} not ruled out and nearly as well supported")
                conclusion = "probable_cause"
            sources = {evidence[i].source for i in cause_ids}
            if conclusion == "root_cause_identified" and deps.executor.data_gaps and len(sources) < 2:
                warnings.append("root_cause_identified downgraded to probable_cause: some queries found no data and "
                                "the cause rests on a single evidence source")
                conclusion = "probable_cause"
        if conclusion != "insufficient_evidence":
            probable_cause = ProbableCause(hypothesis_id=hid, category=analysis.category, service=analysis.service,
                                           component=analysis.component, summary=analysis.summary,
                                           confidence=analysis.confidence, causal_chain=analysis.causal_chain,
                                           evidence_ids=cause_ids)
    chosen = probable_cause.hypothesis_id if probable_cause else None

    # ---- confirmed evidence -------------------------------------------
    confirmed_ids = keep_verified(draft.confirmed_evidence_ids, "confirmed evidence") or cause_ids
    confirmed = [CitedEvidence(evidence_id=e.id, source=e.source, service=e.service, observation=e.observation,
                               record_ids=e.record_ids) for e in (evidence[i] for i in confirmed_ids)]

    # ---- ruled out and unverified -------------------------------------
    ruled_out: list[RuledOutHypothesis] = []
    for r in analysis.ruled_out:
        h = hypotheses.get(r.hypothesis_id)
        if h is None or h.id == chosen:
            continue
        ruled_out.append(RuledOutHypothesis(hypothesis_id=h.id, statement=h.statement, reason=r.reason,
                                            evidence_ids=keep_verified(r.evidence_ids, f"ruled out {h.id}")))
    ruled_ids = {r.hypothesis_id for r in ruled_out}
    for h in state.hypotheses:
        if h.status == "refuted" and h.id not in ruled_ids and h.id != chosen:
            ruled_out.append(RuledOutHypothesis(hypothesis_id=h.id, statement=h.statement,
                                                reason=h.reasoning or "Refuted during investigation.",
                                                evidence_ids=[i for i in h.contradicting_evidence if i in verified]))
            ruled_ids.add(h.id)

    notes = {n.hypothesis_id: n.why_unverified for n in draft.unverified_notes}
    unverified = [
        UnverifiedHypothesis(hypothesis_id=h.id, statement=h.statement, status=h.status,
                             why_unverified=notes.get(h.id) or h.reasoning or "Not tested before the budget ran out.")
        for h in state.hypotheses if h.id != chosen and h.id not in ruled_ids
    ]

    # ---- timeline, actions, stats -------------------------------------
    timeline = sorted(
        (TimelineEvent(time=t.time, event=t.event, evidence_ids=[i for i in t.evidence_ids if i in evidence])
         for t in draft.timeline),
        key=lambda t: t.time,
    )
    actions = [RecommendedAction(action=a.action, rationale=a.rationale) for a in draft.recommended_actions]
    ex = deps.executor
    stats = InvestigationStats(
        model=deps.llm.model, iterations=state.iteration, tool_calls=ex.used,
        tool_errors=sum(not c.ok for c in ex.calls), tool_budget=ex.max_calls, budget_exhausted=ex.remaining == 0,
        llm_calls=deps.llm.usage.calls, input_tokens=deps.llm.usage.input_tokens,
        output_tokens=deps.llm.usage.output_tokens, duration_seconds=round(time.monotonic() - deps.started, 1),
    )
    return InvestigationReport(
        incident_id=state.incident.id, title=state.incident.title, conclusion=conclusion, summary=draft.summary,
        confirmed_evidence=confirmed, probable_cause=probable_cause, unverified_hypotheses=unverified,
        ruled_out=ruled_out, timeline=timeline, recommended_actions=actions,
        evidence_gaps=analysis.gaps + [f"No data: {g}" for g in deps.executor.data_gaps],
        warnings=warnings, stats=stats,
    )


def render_markdown(report: InvestigationReport) -> str:
    """A readable version of the report for the terminal."""
    label = {"root_cause_identified": "Root cause identified", "probable_cause": "Probable cause",
             "insufficient_evidence": "Insufficient evidence"}[report.conclusion]
    out = [f"# {report.incident_id}: {report.title}", "", f"**Conclusion:** {label}", "", report.summary, ""]
    if report.probable_cause:
        pc = report.probable_cause
        where = pc.service + (f" / {pc.component}" if pc.component else "")
        out += [f"## Probable cause ({pc.confidence:.0%} confidence)", "",
                f"**{pc.category}** in {where}", "", pc.summary, ""]
        out += [f"{i}. {step}" for i, step in enumerate(pc.causal_chain, 1)]
        out += ["", f"Evidence: {', '.join(pc.evidence_ids)}", ""]
    out += ["## Confirmed evidence", ""]
    for e in report.confirmed_evidence:
        refs = ", ".join(e.record_ids[:4]) + (" ..." if len(e.record_ids) > 4 else "")
        out.append(f"- **{e.evidence_id}** [{e.source}, {e.service}] {e.observation} ({refs})")
    if report.ruled_out:
        out += ["", "## Ruled out", ""]
        out += [f"- {r.hypothesis_id}: {r.statement} *Because:* {r.reason}" for r in report.ruled_out]
    if report.unverified_hypotheses:
        out += ["", "## Unverified hypotheses", ""]
        out += [f"- {u.hypothesis_id} ({u.status}): {u.statement} *Why:* {u.why_unverified}"
                for u in report.unverified_hypotheses]
    if report.timeline:
        out += ["", "## Timeline (UTC)", ""]
        out += [f"- {t.time:%H:%M:%S} {t.event} ({', '.join(t.evidence_ids)})" for t in report.timeline]
    if report.recommended_actions:
        out += ["", "## Recommended actions (need human approval)", ""]
        out += [f"- {a.action}: {a.rationale}" for a in report.recommended_actions]
    if report.evidence_gaps:
        out += ["", "## Gaps", ""] + [f"- {g}" for g in report.evidence_gaps]
    if report.warnings:
        out += ["", "## Engine warnings", ""] + [f"- {w}" for w in report.warnings]
    s = report.stats
    out += ["", f"_{s.model}: {s.iterations} investigation rounds, {s.tool_calls}/{s.tool_budget} tool calls "
                f"({s.tool_errors} errors), {s.llm_calls} LLM calls, {s.input_tokens:,} input / "
                f"{s.output_tokens:,} output tokens, {s.duration_seconds}s_"]
    return "\n".join(out)
