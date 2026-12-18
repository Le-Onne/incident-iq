"""Score diagnoses against the answer keys (evaluation/scenarios) and ground truth (ground_truth.json).

Definitions (also in evaluation/README.md):

* **Root-cause accuracy**: share of scenarios answered correctly. On an answerable
  scenario the system must name a cause (``root_cause_identified`` or
  ``probable_cause``) whose category and service both match the answer key. On an
  inconclusive scenario it must *not* name a cause (``insufficient_evidence``).
* **False conclusion rate**: share of scenarios where the system named a cause that
  is wrong, or named any cause on an inconclusive scenario.
* **Missed rate**: answerable scenarios where the system named no cause.
* **Evidence precision / recall** (signal level): a cited record counts toward every
  labelled signal it belongs to. Recall = required signals cited / required
  signals. Precision = cited signals that are required or supporting / all cited
  labelled signals (citing a distractor lowers it). Records that belong to no
  signal are reported separately as unlabelled evidence items.
* **Tool efficiency**: tool calls, tool errors, and tool calls per correct answer.
* **Latency**: wall-clock seconds per investigation.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone

from evaluation.categories import normalise
from evaluation.models import CaseScore, Diagnosis, Summary
from simulator.models import ExpectedDiagnosis, GroundTruth

COMMITTED = ("root_cause_identified", "probable_cause")


def record_signals(truth: GroundTruth) -> dict[str, set[str]]:
    index: dict[str, set[str]] = defaultdict(set)
    for s in truth.signals:
        for r in s.record_ids:
            index[r].add(s.key)
    return index


def score_case(diagnosis: Diagnosis, expected: ExpectedDiagnosis, truth: GroundTruth) -> CaseScore:
    if diagnosis.scenario_id != expected.scenario_id or truth.scenario_id != expected.scenario_id:
        raise ValueError(f"mismatched scenario ids: {diagnosis.scenario_id}, {expected.scenario_id}, "
                         f"{truth.scenario_id}")
    answerable = expected.expected_conclusion == "root_cause_identified"
    committed = diagnosis.error is None and diagnosis.conclusion in COMMITTED
    category_match = committed and normalise(diagnosis.category) == expected.root_cause.category
    service_match = committed and (diagnosis.service or "").strip().lower() == expected.root_cause.service
    cause_match = category_match and service_match
    if diagnosis.error is not None:
        correct = False
    elif answerable:
        correct = cause_match
    else:
        correct = not committed

    index = record_signals(truth)
    cited: set[str] = set()
    unlabelled = 0
    for item in diagnosis.evidence_items:
        hits = set().union(*(index.get(r, set()) for r in item)) if item else set()
        cited |= hits
        if not hits:
            unlabelled += 1
    required = set(expected.required_evidence)
    relevant = required | set(expected.supporting_evidence)
    distractors = set(expected.distractors)
    precision = len(cited & relevant) / len(cited) if cited else None
    recall = len(cited & required) / len(required) if required else None

    return CaseScore(
        scenario_id=expected.scenario_id, incident_type=expected.incident_type, case_type=expected.case_type,
        difficulty=expected.difficulty, expected_conclusion=expected.expected_conclusion,
        expected_category=expected.root_cause.category, expected_service=expected.root_cause.service,
        conclusion=diagnosis.conclusion, category=normalise(diagnosis.category), service=diagnosis.service,
        committed=committed, category_match=category_match, service_match=service_match, correct=correct,
        false_conclusion=committed and (not answerable or not cause_match),
        missed=answerable and not committed,
        cited_signals=sorted(cited), required_cited=sorted(cited & required),
        required_missed=sorted(required - cited), distractors_cited=sorted(cited & distractors),
        evidence_precision=precision, evidence_recall=recall, unlabelled_evidence_items=unlabelled,
        tool_calls=diagnosis.tool_calls, tool_errors=diagnosis.tool_errors,
        duration_seconds=diagnosis.duration_seconds, cost_usd=diagnosis.cost_usd, error=diagnosis.error,
    )


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return round(statistics.fmean(vals), 4) if vals else None


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _group(scores: list[CaseScore]) -> dict[str, float | int | None]:
    answerable = [s for s in scores if s.expected_conclusion == "root_cause_identified"]
    return {
        "scenarios": len(scores),
        "accuracy": _rate(sum(s.correct for s in scores), len(scores)),
        "false_conclusion_rate": _rate(sum(s.false_conclusion for s in scores), len(scores)),
        "missed_rate": _rate(sum(s.missed for s in answerable), len(answerable)),
        "evidence_precision": _mean(s.evidence_precision for s in scores),
        "evidence_recall": _mean(s.evidence_recall for s in scores),
        "mean_tool_calls": _mean(s.tool_calls for s in scores),
    }


def summarise(system: str, model: str, scores: list[CaseScore]) -> Summary:
    if not scores:
        raise ValueError("nothing to summarise")
    answerable = [s for s in scores if s.expected_conclusion == "root_cause_identified"]
    inconclusive = [s for s in scores if s.expected_conclusion != "root_cause_identified"]
    correct = sum(s.correct for s in scores)
    calls = sum(s.tool_calls for s in scores)
    latencies = sorted(s.duration_seconds for s in scores)
    p95 = latencies[min(len(latencies) - 1, max(0, round(0.95 * len(latencies)) - 1))]
    costs = [s.cost_usd for s in scores if s.cost_usd is not None]
    by_case: dict[str, list[CaseScore]] = defaultdict(list)
    by_type: dict[str, list[CaseScore]] = defaultdict(list)
    for s in scores:
        by_case[s.case_type].append(s)
        by_type[s.incident_type].append(s)
    return Summary(
        system=system, model=model, created_at=datetime.now(timezone.utc), scenarios=len(scores),
        answerable=len(answerable), inconclusive=len(inconclusive),
        root_cause_accuracy=round(correct / len(scores), 4),
        accuracy_answerable=_rate(sum(s.correct for s in answerable), len(answerable)),
        correct_abstention_rate=_rate(sum(s.correct for s in inconclusive), len(inconclusive)),
        false_conclusion_rate=round(sum(s.false_conclusion for s in scores) / len(scores), 4),
        missed_rate=_rate(sum(s.missed for s in answerable), len(answerable)) or 0.0,
        mean_evidence_precision=_mean(s.evidence_precision for s in scores),
        mean_evidence_recall=_mean(s.evidence_recall for s in scores),
        distractor_citation_rate=round(sum(bool(s.distractors_cited) for s in scores) / len(scores), 4),
        mean_tool_calls=round(calls / len(scores), 2),
        tool_error_rate=_rate(sum(s.tool_errors for s in scores), calls),
        tool_calls_per_correct=round(calls / correct, 2) if correct else None,
        latency_mean_s=round(statistics.fmean(latencies), 2), latency_median_s=round(statistics.median(latencies), 2),
        latency_p95_s=round(p95, 2),
        total_input_tokens=0, total_output_tokens=0,
        total_cost_usd=round(sum(costs), 4) if costs else None,
        errors=sum(s.error is not None for s in scores),
        by_case_type={k: _group(v) for k, v in sorted(by_case.items())},
        by_incident_type={k: _group(v) for k, v in sorted(by_type.items())},
    )
