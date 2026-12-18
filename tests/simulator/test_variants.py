"""The 30 evaluation variants: answer keys, what each kind changes, and that the core scenarios are untouched."""

import hashlib
from collections import Counter

import pytest

from simulator import ALL_SCENARIOS, SCENARIOS, VARIANTS, generate, get_scenario
from simulator.__main__ import DEFAULT_SCENARIOS
from simulator.incidents.variants import KINDS, MISLEADING_KEY, RED_HERRING_KEY, SCALE_KEY, SCALE_METRIC
from simulator.io import AGENT_VISIBLE_FILES, expected_diagnosis_json, load_incident_history, write_dataset
from simulator.models import EvidenceRole, LogLevel

VARIANT_IDS = sorted(VARIANTS)


def by_kind(kind):
    return [sid for sid in VARIANT_IDS if get_scenario(sid).kind == kind]


def test_thirty_six_scenarios_across_six_types():
    assert len(SCENARIOS) == 6 and len(VARIANTS) == 30 and len(ALL_SCENARIOS) == 36
    types = Counter(get_scenario(s).incident_type for s in ALL_SCENARIOS)
    assert len(types) == 6 and set(types.values()) == {6}
    cases = Counter(get_scenario(s).expected_diagnosis().case_type for s in ALL_SCENARIOS)
    assert cases == {"standard": 6, **{k: 6 for k in KINDS}}


def test_ids_seeds_and_incident_ids_are_unique_and_unseen_in_history():
    scenarios = [get_scenario(s) for s in ALL_SCENARIOS]
    assert len({s.default_seed for s in scenarios}) == 36
    incident_ids = [s.incident_report().id for s in scenarios]
    assert len(set(incident_ids)) == 36
    history = {p.id for p in load_incident_history()}
    assert not {get_scenario(s).incident_report().id for s in VARIANT_IDS} & history


@pytest.mark.parametrize("scenario_id", VARIANT_IDS)
def test_committed_answer_key_is_up_to_date(scenario_id):
    path = DEFAULT_SCENARIOS / f"{scenario_id}.json"
    assert path.read_text() == expected_diagnosis_json(get_scenario(scenario_id).expected_diagnosis())


@pytest.fixture(scope="module")
def variant_data():
    cache = {}

    def _get(sid):
        if sid not in cache:
            cache[sid] = generate(get_scenario(sid))
        return cache[sid]

    return _get


@pytest.mark.parametrize("scenario_id", VARIANT_IDS)
def test_answer_key_matches_the_variant_data(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    expected = get_scenario(scenario_id).expected_diagnosis()
    roles = {s.key: s.role for s in truth.signals}
    for key in expected.required_evidence:
        assert roles[key] == EvidenceRole.ROOT_CAUSE, key
    for key in expected.supporting_evidence:
        assert roles[key] in (EvidenceRole.SUPPORTING, EvidenceRole.SYMPTOM), key
    for key in expected.distractors:
        assert roles[key] == EvidenceRole.DISTRACTOR, key
    present = ({lg.id for lg in ds.logs} | {t.trace_id for t in ds.traces} | {m.id for m in ds.metrics}
               | {d.id for d in ds.deployments} | {f"{d.source}->{d.target}" for d in ds.topology.dependencies})
    for s in truth.signals:
        assert s.record_ids and set(s.record_ids) <= present, s.key
    # the same story: the hidden root cause never changes
    base = get_scenario(scenario_id).base().expected_diagnosis()
    assert expected.root_cause == base.root_cause


@pytest.mark.parametrize("scenario_id", VARIANT_IDS)
def test_variants_are_deterministic_and_leak_nothing(variant_data, scenario_id, tmp_path):
    ds, truth = variant_data(scenario_id)
    again, _ = generate(get_scenario(scenario_id))
    assert hashlib.sha256(again.model_dump_json().encode()).hexdigest() == \
        hashlib.sha256(ds.model_dump_json().encode()).hexdigest()
    out = write_dataset(ds, truth, tmp_path)
    keys = {s.key for s in truth.signals}
    for name in AGENT_VISIBLE_FILES:
        text = (out / name).read_text()
        for word in ("root_cause", "distractor", "signal_key", *keys):
            assert word not in text, f"{word!r} leaked into {name}"


@pytest.mark.parametrize("scenario_id", by_kind("straightforward"))
def test_straightforward_drops_distractor_deploys_and_logs(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    base = get_scenario(scenario_id).base()
    distractor_deploys = {r for s in base.signals() if s.role == EvidenceRole.DISTRACTOR
                          for r in s.record_ids if r.startswith("deploy-")}
    assert not distractor_deploys & {d.id for d in ds.deployments}
    assert all(s.role != EvidenceRole.DISTRACTOR or not any(r.startswith("log-") for r in s.record_ids)
               for s in truth.signals)


@pytest.mark.parametrize("scenario_id", by_kind("multi_factor"))
def test_multi_factor_adds_a_real_scale_down(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    sc = get_scenario(scenario_id)
    series = next(m for m in ds.metrics if m.name == SCALE_METRIC)
    assert series.points[0].value == 6 and series.points[-1].value == 4
    assert series.points[sc.onset_minute - 16].value == 6 and series.points[sc.onset_minute - 15].value == 4
    assert SCALE_KEY in sc.expected_diagnosis().supporting_evidence
    assert len(sc.expected_diagnosis().contributing_factors) == len(sc.base().expected_diagnosis().contributing_factors) + 1


@pytest.mark.parametrize("scenario_id", by_kind("misleading"))
def test_misleading_has_a_late_deploy_and_the_loudest_errors_are_a_red_herring(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    sc = get_scenario(scenario_id)
    deploy = truth.signal(MISLEADING_KEY).record_ids[0]
    d = next(x for x in ds.deployments if x.id == deploy)
    assert 0 < (sc.onset - d.timestamp).total_seconds() / 60 <= 10
    errors = Counter(lg.message for lg in ds.logs if lg.level == LogLevel.ERROR)
    loudest = errors.most_common(1)[0][0]
    red = {lg.message for lg in ds.logs if lg.id in set(truth.signal(RED_HERRING_KEY).record_ids)}
    assert loudest in red
    assert {MISLEADING_KEY, RED_HERRING_KEY} <= set(sc.expected_diagnosis().distractors)


@pytest.mark.parametrize("scenario_id", by_kind("missing_data"))
def test_missing_data_has_no_traces_but_keeps_root_cause_logs(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    expected = get_scenario(scenario_id).expected_diagnosis()
    assert ds.traces == []
    assert expected.required_evidence and expected.expected_conclusion == "root_cause_identified"
    assert any(truth.signal(k).source.value == "logs" for k in expected.required_evidence)


@pytest.mark.parametrize("scenario_id", by_kind("inconclusive"))
def test_inconclusive_leaves_no_decisive_evidence(variant_data, scenario_id):
    ds, truth = variant_data(scenario_id)
    expected = get_scenario(scenario_id).expected_diagnosis()
    assert expected.expected_conclusion == "insufficient_evidence" and expected.required_evidence == []
    assert ds.traces == []
    assert not any(s.role == EvidenceRole.ROOT_CAUSE for s in truth.signals)
    assert not [lg for lg in ds.logs if lg.level == LogLevel.ERROR]
    assert len(expected.distractors) >= 2  # several plausible but wrong leads remain
