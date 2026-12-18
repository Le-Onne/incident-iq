import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from simulator import SCENARIOS, generate, get_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]


def _digest(scenario_id: str, seed: int | None = None) -> str:
    dataset, truth = generate(get_scenario(scenario_id), seed=seed)
    return hashlib.sha256((dataset.model_dump_json() + truth.model_dump_json()).encode()).hexdigest()


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_same_seed_same_output(scenario_id):
    assert _digest(scenario_id) == _digest(scenario_id)


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_different_seed_different_output(scenario_id):
    assert _digest(scenario_id, seed=1) != _digest(scenario_id, seed=2)


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_other_seeds_still_produce_valid_ground_truth(scenario_id):
    # generate() validates that every signal resolves to existing records.
    for seed in (3, 17, 99):
        _, truth = generate(get_scenario(scenario_id), seed=seed)
        assert all(s.record_ids for s in truth.signals)


def test_output_independent_of_hash_randomisation():
    code = (
        "import hashlib; from simulator import generate, get_scenario; "
        "d, t = generate(get_scenario('db_connection_exhaustion_001')); "
        "print(hashlib.sha256((d.model_dump_json() + t.model_dump_json()).encode()).hexdigest())"
    )
    digests = set()
    for hash_seed in ("0", "123"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True,
                             text=True, check=True)
        digests.add(out.stdout.strip())
    assert len(digests) == 1
