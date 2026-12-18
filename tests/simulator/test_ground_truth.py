import json

import pytest

from simulator import SCENARIOS, get_scenario
from simulator.io import AGENT_VISIBLE_FILES, GROUND_TRUTH_FILE, load_expected_diagnosis, write_dataset
from simulator.__main__ import DEFAULT_SCENARIOS
from simulator.io import expected_diagnosis_json
from simulator.models import EvidenceRole

SCENARIO_IDS = sorted(SCENARIOS)


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_committed_expected_diagnosis_is_up_to_date(scenario_id):
    """evaluation/scenarios/*.json must match the scenario definition.

    If this fails after an intentional change, run: python -m simulator export-expected
    """
    path = DEFAULT_SCENARIOS / f"{scenario_id}.json"
    assert path.exists(), f"missing {path}"
    assert path.read_text() == expected_diagnosis_json(get_scenario(scenario_id).expected_diagnosis())
    assert load_expected_diagnosis(path).scenario_id == scenario_id


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_expected_diagnosis_references_declared_signals(generated, scenario_id):
    _, truth = generated(scenario_id)
    expected = get_scenario(scenario_id).expected_diagnosis()
    roles = {s.key: s.role for s in truth.signals}

    for key in expected.required_evidence:
        assert roles[key] == EvidenceRole.ROOT_CAUSE, key
    for key in expected.supporting_evidence:
        assert roles[key] in (EvidenceRole.SUPPORTING, EvidenceRole.SYMPTOM), key
    for key in expected.distractors:
        assert roles[key] == EvidenceRole.DISTRACTOR, key
    labelled = set(expected.required_evidence) | set(expected.supporting_evidence) | set(expected.distractors)
    assert not (set(expected.required_evidence) & set(expected.distractors))
    # every root-cause and distractor signal is accounted for in the answer key
    for key, role in roles.items():
        if role in (EvidenceRole.ROOT_CAUSE, EvidenceRole.DISTRACTOR):
            assert key in labelled, key


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_every_scenario_has_distractors_and_a_wrong_answer(scenario_id):
    expected = get_scenario(scenario_id).expected_diagnosis()
    assert len(expected.distractors) >= 2
    assert expected.incorrect_conclusions
    assert all(
        (c.category, c.service) != (expected.root_cause.category, expected.root_cause.service)
        for c in expected.incorrect_conclusions
    )


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_ground_truth_does_not_leak_into_agent_files(generated, scenario_id, tmp_path):
    ds, truth = generated(scenario_id)
    out = write_dataset(ds, truth, tmp_path)
    files = {p.name for p in out.iterdir()}
    assert files == set(AGENT_VISIBLE_FILES) | {GROUND_TRUTH_FILE}

    signal_keys = {s.key for s in truth.signals}
    for name in AGENT_VISIBLE_FILES:
        text = (out / name).read_text()
        for word in ("root_cause", "distractor", "signal_key", *signal_keys):
            assert word not in text, f"{word!r} leaked into {name}"

    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["counts"]["logs"] == len(ds.logs)
    assert sum(1 for _ in (out / "logs.jsonl").open()) == len(ds.logs)
