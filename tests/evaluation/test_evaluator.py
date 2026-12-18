"""Scoring rules, on hand-made diagnoses against real answer keys and ground truth."""

import pytest

from evaluation.categories import normalise
from evaluation.evaluator import score_case, summarise
from evaluation.models import Diagnosis
from simulator import generate, get_scenario

ANSWERABLE = "db_connection_exhaustion_001"
INCONCLUSIVE = "db_connection_exhaustion_006"


@pytest.fixture(scope="module")
def case():
    cache = {}

    def _get(sid):
        if sid not in cache:
            sc = get_scenario(sid)
            cache[sid] = (sc.expected_diagnosis(), generate(sc)[1])
        return cache[sid]

    return _get


def records(truth, key, n=2):
    return truth.signal(key).record_ids[:n]


def diag(sid, conclusion, category=None, service=None, items=(), **kw):
    return Diagnosis(scenario_id=sid, system="test", model="test", conclusion=conclusion, category=category,
                     service=service, evidence_items=[list(i) for i in items], **kw)


def test_correct_cause_with_evidence(case):
    expected, truth = case(ANSWERABLE)
    items = [records(truth, k) for k in expected.required_evidence] + [records(truth, "auth_cache_warnings")]
    s = score_case(diag(ANSWERABLE, "root_cause_identified", "Connection Pool Exhaustion", "payment-service",
                        items, tool_calls=9), expected, truth)
    assert s.correct and not s.false_conclusion and not s.missed
    assert s.evidence_recall == 1.0
    assert s.distractors_cited == ["auth_cache_warnings"]
    assert s.evidence_precision == pytest.approx(4 / 5)
    assert s.unlabelled_evidence_items == 0


def test_probable_cause_counts_if_right(case):
    expected, truth = case(ANSWERABLE)
    s = score_case(diag(ANSWERABLE, "probable_cause", "database_connection_exhaustion", "payment-service"),
                   expected, truth)
    assert s.correct and s.evidence_precision is None and s.evidence_recall == 0.0


@pytest.mark.parametrize("category,service", [
    ("deployment_regression", "order-service"),      # the distractor deploy
    ("database_connection_exhaustion", "postgres-primary"),  # right mechanism, wrong component
])
def test_wrong_cause_is_a_false_conclusion(case, category, service):
    expected, truth = case(ANSWERABLE)
    s = score_case(diag(ANSWERABLE, "root_cause_identified", category, service), expected, truth)
    assert not s.correct and s.false_conclusion and not s.missed


def test_abstaining_on_an_answerable_case_is_a_miss(case):
    expected, truth = case(ANSWERABLE)
    s = score_case(diag(ANSWERABLE, "insufficient_evidence"), expected, truth)
    assert not s.correct and s.missed and not s.false_conclusion


def test_inconclusive_cases_reward_abstaining(case):
    expected, truth = case(INCONCLUSIVE)
    assert score_case(diag(INCONCLUSIVE, "insufficient_evidence"), expected, truth).correct
    # naming the real hidden cause is still overclaiming: the data cannot show it
    s = score_case(diag(INCONCLUSIVE, "probable_cause", "database_connection_exhaustion", "payment-service"),
                   expected, truth)
    assert not s.correct and s.false_conclusion and s.evidence_recall is None


def test_a_failed_run_is_never_correct(case):
    expected, truth = case(INCONCLUSIVE)
    s = score_case(diag(INCONCLUSIVE, "error", error="LLMAPIError: overloaded"), expected, truth)
    assert not s.correct and not s.false_conclusion and s.error


def test_unlabelled_records_are_counted(case):
    expected, truth = case(ANSWERABLE)
    s = score_case(diag(ANSWERABLE, "probable_cause", "database_connection_exhaustion", "payment-service",
                        [["log-000001"], ["not-a-record"]]), expected, truth)
    assert s.unlabelled_evidence_items >= 1


def test_mismatched_scenarios_are_rejected(case):
    expected, truth = case(ANSWERABLE)
    with pytest.raises(ValueError):
        score_case(diag(INCONCLUSIVE, "insufficient_evidence"), expected, truth)


def test_category_normalisation():
    assert normalise("Database connection exhaustion") == "database_connection_exhaustion"
    assert normalise("memory-leak") == "resource_exhaustion"
    assert normalise("downstream latency") == "downstream_dependency_latency"
    assert normalise(None) is None


def test_summary(case):
    e1, t1 = case(ANSWERABLE)
    e2, t2 = case(INCONCLUSIVE)
    scores = [
        score_case(diag(ANSWERABLE, "probable_cause", "database_connection_exhaustion", "payment-service",
                        tool_calls=4, duration_seconds=2.0), e1, t1),
        score_case(diag(INCONCLUSIVE, "root_cause_identified", "deployment_regression", "order-service",
                        tool_calls=6, duration_seconds=4.0), e2, t2),
    ]
    s = summarise("test", "test", scores)
    assert s.scenarios == 2 and s.answerable == 1 and s.inconclusive == 1
    assert s.root_cause_accuracy == 0.5 and s.accuracy_answerable == 1.0 and s.correct_abstention_rate == 0.0
    assert s.false_conclusion_rate == 0.5 and s.missed_rate == 0.0
    assert s.mean_tool_calls == 5 and s.tool_calls_per_correct == 10
    assert s.latency_median_s == 3.0
    assert set(s.by_case_type) == {"standard", "inconclusive"}
