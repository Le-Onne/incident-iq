import os

import pytest

from simulator import generate, get_scenario

SCENARIO_IDS = ["db_connection_exhaustion_001", "deployment_regression_001"]


@pytest.fixture(scope="session")
def generated():
    """Cache one generation per scenario for the whole test session."""
    cache = {}

    def _get(scenario_id: str):
        if scenario_id not in cache:
            cache[scenario_id] = generate(get_scenario(scenario_id))
        return cache[scenario_id]

    return _get


def _engine_for(backend: str):
    from backend.app.database import drop_schema, init_schema, make_engine

    if backend == "sqlite":
        engine = make_engine("sqlite://")
    else:
        # A dedicated, throwaway database: the schema is dropped and recreated.
        url = os.environ.get("TEST_DATABASE_URL")
        if not url:
            pytest.skip("set TEST_DATABASE_URL to run the PostgreSQL tests")
        engine = make_engine(url)
        drop_schema(engine)
    init_schema(engine)
    return engine


@pytest.fixture(scope="session", params=["sqlite", "postgres"])
def repository(request, generated):
    """Repository with both scenarios and the incident history loaded, on each backend."""
    from backend.app.database import IncidentRepository, session_factory
    from simulator.io import load_incident_history

    engine = _engine_for(request.param)
    repo = IncidentRepository(session_factory(engine))
    for sid in SCENARIO_IDS:
        repo.load_dataset(generated(sid)[0])
    repo.load_incident_history(load_incident_history())
    yield repo
    engine.dispose()


@pytest.fixture(scope="session")
def tools_for(repository, generated):
    """``tools_for(scenario_id)`` -> {tool name: tool} bound to that scenario."""
    from backend.app.services import TelemetryStore
    from backend.app.tools import ToolContext, build_tools

    cache = {}

    def _get(scenario_id: str):
        if scenario_id not in cache:
            ctx = ToolContext(TelemetryStore(generated(scenario_id)[0]), repository)
            cache[scenario_id] = build_tools(ctx)
        return cache[scenario_id]

    return _get
