import pytest

from backend.app.database import IncidentRepository, init_schema, make_engine, session_factory
from backend.app.services import TelemetryStore
from simulator.io import load_incident_history


@pytest.fixture
def env_for(generated):
    """``env_for(scenario_id)`` -> (telemetry, repository) on a fresh in-memory database."""

    def _make(scenario_id):
        dataset, _ = generated(scenario_id)
        engine = make_engine("sqlite://")
        init_schema(engine)
        repo = IncidentRepository(session_factory(engine))
        repo.load_dataset(dataset)
        repo.load_incident_history(load_incident_history())
        return TelemetryStore(dataset), repo

    return _make
