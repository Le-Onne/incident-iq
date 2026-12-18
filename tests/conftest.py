import pytest

from simulator import generate, get_scenario


@pytest.fixture(scope="session")
def generated():
    """Cache one generation per scenario for the whole test session."""
    cache = {}

    def _get(scenario_id: str):
        if scenario_id not in cache:
            cache[scenario_id] = generate(get_scenario(scenario_id))
        return cache[scenario_id]

    return _get
