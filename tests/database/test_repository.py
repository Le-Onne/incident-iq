"""Repository behaviour, run against SQLite and (when configured) PostgreSQL."""

from datetime import datetime, timezone

import pytest

from backend.app.database import DatasetNotLoaded
from simulator.io import load_incident_history
from tests.conftest import SCENARIO_IDS


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_deployments_round_trip_newest_first(repository, generated, sid):
    ds, _ = generated(sid)
    stored = repository.list_deployments(sid)
    expected = sorted(ds.deployments, key=lambda d: d.timestamp, reverse=True)
    assert [d.model_dump() for d in stored] == [d.model_dump() for d in expected]
    assert all(d.timestamp.tzinfo is not None and d.timestamp.utcoffset().total_seconds() == 0 for d in stored)


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_deployment_filters(repository, generated, sid):
    ds, _ = generated(sid)
    in_window = repository.list_deployments(sid, start=ds.window.start, end=ds.window.end)
    assert in_window and all(ds.window.start <= d.timestamp <= ds.window.end for d in in_window)
    payment = repository.list_deployments(sid, service="payment-service")
    assert payment and {d.service for d in payment} == {"payment-service"}


@pytest.mark.parametrize("sid", SCENARIO_IDS)
def test_topology_round_trip(repository, generated, sid):
    ds, _ = generated(sid)
    topo = repository.get_topology(sid)
    assert {c.name for c in topo.components} == {c.name for c in ds.topology.components}
    key = lambda d: (d.source, d.target)  # noqa: E731
    assert sorted(topo.dependencies, key=key) == sorted(ds.topology.dependencies, key=key)


def test_datasets_are_isolated(repository):
    ids_a = {d.id for d in repository.list_deployments(SCENARIO_IDS[0])}
    ids_b = {d.id for d in repository.list_deployments(SCENARIO_IDS[1])}
    assert "deploy-order-service-3.9.0" in ids_a and "deploy-order-service-3.9.0" not in ids_b
    assert "deploy-inventory-service-2.4.0" in ids_b and "deploy-inventory-service-2.4.0" not in ids_a


def test_reloading_a_dataset_replaces_it(repository, generated):
    sid = SCENARIO_IDS[0]
    before = repository.list_deployments(sid)
    repository.load_dataset(generated(sid)[0])
    assert repository.list_deployments(sid) == before
    assert repository.dataset_ids() == sorted(SCENARIO_IDS)


def test_incident_history_round_trip_and_cutoff(repository):
    history = load_incident_history()
    stored = repository.list_incident_history()
    assert {i.id for i in stored} == {i.id for i in history}
    assert [i.started_at for i in stored] == sorted((i.started_at for i in stored), reverse=True)
    cutoff = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert all(i.started_at < cutoff for i in repository.list_incident_history(before=cutoff))
    regressions = repository.list_incident_history(category="deployment_regression")
    assert regressions and {i.root_cause_category for i in regressions} == {"deployment_regression"}


def test_unknown_dataset_is_rejected(repository):
    with pytest.raises(DatasetNotLoaded):
        repository.require_dataset("no_such_scenario")
