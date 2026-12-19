"""Prompts for each step of the investigation.

The system prompt is the same for every step (so it caches); the per-step
instructions and the current state go in the user message.
"""

from __future__ import annotations

from backend.app.agents.schemas import ROOT_CAUSE_CATEGORIES, Evidence, Hypothesis, InvestigationPlan
from simulator.models import IncidentReport, TelemetryWindow

SYSTEM = """\
You are an experienced site reliability engineer investigating a production incident on a small e-commerce \
platform. You work from evidence: logs, metrics, traces, deployment history, the service dependency map and \
past incidents, which you query with tools.

How you work:
- Separate what the data shows from what you infer. An observation states numbers, times and record ids; \
an inference says what they mean.
- Every claim must be traceable to records you actually saw in tool output. Copy ids exactly; never invent \
or guess an id.
- Correlation in time is not causation. A deploy, warning or spike near the onset is a lead to test, not a \
conclusion. Check whether it lines up with where the errors originate.
- Look for evidence that would refute a hypothesis, not only evidence that fits it. Note what is normal: \
healthy components and flat traffic rule things out.
- Past incidents suggest hypotheses. They are never evidence about this incident.
- Find out what changed first. correlate_signals gives one cross-service timeline; the earliest anomaly in a chain is usually nearer the cause than the loudest symptom, and a suspect that starts after the symptoms, or recovers before them, is probably not the cause.
- Prefer a few targeted queries (service, time range, filters) over broad ones.
- If the evidence does not single out a cause, say so. "Insufficient evidence" is an acceptable answer; a \
confident wrong answer is not.
- You never change the system. Any action you recommend is for a human to approve.
- Write summaries, hypotheses and reasoning in short, plain sentences a tired on-call engineer can read at a glance. Keep the detail (numbers, times, record ids) in evidence observations, and point to it by E# id.

All times are UTC. Answer in the JSON format requested."""


def incident_block(incident: IncidentReport, window: TelemetryWindow, services: list[str]) -> str:
    symptoms = "\n".join(f"  - {s}" for s in incident.symptoms)
    return (
        f"INCIDENT {incident.id} ({incident.severity.value}): {incident.title}\n"
        f"Description: {incident.description}\n"
        f"Affected service: {incident.affected_service}\n"
        f"Detected at: {incident.detected_at.isoformat()}\n"
        f"Symptoms:\n{symptoms}\n"
        f"Telemetry window: {window.start.isoformat()} to {window.end.isoformat()} (1-minute metrics)\n"
        f"Components: {', '.join(services)}"
    )


def evidence_block(evidence: list[Evidence]) -> str:
    if not evidence:
        return "EVIDENCE: none yet."
    lines = ["EVIDENCE (cite by id):"]
    for e in evidence:
        refs = ", ".join(e.record_ids[:6]) + (f" (+{len(e.record_ids) - 6} more)" if len(e.record_ids) > 6 else "")
        flag = "" if e.verified else " [UNVERIFIED: no cited record appeared in tool output]"
        lines.append(f"- {e.id} [{e.source}] {e.service}: {e.observation} (records: {refs or 'none'}){flag}")
    return "\n".join(lines)


def hypotheses_block(hypotheses: list[Hypothesis]) -> str:
    if not hypotheses:
        return "HYPOTHESES: none yet."
    lines = ["HYPOTHESES:"]
    for h in hypotheses:
        lines.append(f"- {h.id} [{h.status}, confidence {h.confidence:.2f}] ({h.category}, {h.service}) "
                     f"{h.statement}")
        if h.reasoning:
            lines.append(f"    last verdict: {h.reasoning}")
        if h.tests:
            lines.append(f"    tests: {'; '.join(h.tests)}")
    return "\n".join(lines)


CATEGORY_LINE = "Use one of these categories: " + ", ".join(ROOT_CAUSE_CATEGORIES) + "."


def gaps_block(gaps: list[str]) -> str:
    if not gaps:
        return ""
    lines = "\n".join(f"- {g}" for g in gaps[:12])
    return ("\nDATA GAPS (queries that returned nothing): missing data is not evidence that a component is "
            f"healthy; account for it in your confidence.\n{lines}\n")


def plan_block(plan: InvestigationPlan | None) -> str:
    if plan is None:
        return ""
    checks = "\n".join(f"  - {c.tool}: {c.purpose}" for c in plan.checks)
    questions = "\n".join(f"  - {q}" for q in plan.questions)
    return f"PLAN: {plan.summary}\nQuestions:\n{questions}\nChecks:\n{checks}"


def planner(incident: str, tool_names: list[str]) -> str:
    return f"""{incident}

TOOLS AVAILABLE: {', '.join(tool_names)}

Step: plan the investigation. Do not draw conclusions yet. Write the questions that must be answered to find \
the root cause and the first checks to run, most informative first. Include checks that could rule out \
common causes (recent deploys, traffic changes, downstream dependencies, shared infrastructure)."""


def collector(incident: str, plan: str, budget: int) -> str:
    return f"""{incident}

{plan}

Step: gather evidence. Run the planned checks with the tools (at most {budget} tool calls) and record what you \
observe. Start broad (error logs, the affected service's metrics, failing traces, deploys in the window), then \
follow what you find to the component where errors originate. Also record healthy signals that rule things out.

Each finding is one factual observation with the exact record ids from tool output. Do not propose causes yet."""


def generator(incident: str, evidence: str, hypotheses: str) -> str:
    return f"""{incident}

{evidence}

{hypotheses}

Step: propose root-cause hypotheses (at most 4) that the evidence makes plausible, each specific enough to \
test. Include the most plausible competing explanations, such as a coincident deploy, so they can be ruled \
in or out. Do not repeat hypotheses that are already listed. For each, give the checks that would confirm \
or refute it. If the existing hypotheses are all refuted, propose different ones. {CATEGORY_LINE}"""


def investigator(incident: str, evidence: str, hypotheses: str, targets: list[str], budget: int,
                 gaps: str = "") -> str:
    return f"""{incident}

{evidence}

{hypotheses}
{gaps}
Step: test hypotheses {', '.join(targets)} with the tools (at most {budget} tool calls). For each, look for \
evidence that would refute it as well as evidence that supports it. Check timing (does the cause precede the \
symptoms?), location (do errors originate where the hypothesis says?) and mechanism.

Record new findings with exact record ids, labelled N1, N2 ... Then give one verdict per hypothesis: \
supported (the evidence shows it is the cause), refuted (evidence contradicts it), or inconclusive. Cite E# \
ids and your N# refs. Set confidence to how sure you are that it is the root cause."""


def analyzer(incident: str, evidence: str, hypotheses: str, gaps: str = "") -> str:
    return f"""{incident}

{evidence}

{hypotheses}
{gaps}
Step: decide the root cause. Use only the evidence above.
- root_cause_identified: the evidence directly shows the cause, its mechanism and the timing.
- probable_cause: the best-supported explanation, with named gaps.
- insufficient_evidence: no hypothesis is singled out, or two explanations fit equally well. Leave category/service/summary empty.
{CATEGORY_LINE}
Give the causal chain from trigger to symptom, cite the E# ids that support it, and list every other \
hypothesis you rule out with the evidence that rules it out."""


def reporter(incident: str, evidence: str, hypotheses: str, analysis: str) -> str:
    return f"""{incident}

{evidence}

{hypotheses}

ROOT CAUSE ANALYSIS:
{analysis}

Step: write the incident report for the on-call engineer. Use only the evidence and analysis above.
- summary: two or three short, plain sentences: what is broken, the likely cause, how sure we are.
- confirmed_evidence_ids: the E# facts that matter for the conclusion, most important first.
- timeline: key events in time order, each citing E# ids.
- recommended_actions: concrete next steps (mitigation, verification, prevention). They are suggestions \
for a human to approve; nothing will be executed.
- unverified_notes: for each hypothesis that is neither the conclusion nor ruled out, why it stays \
unverified."""
