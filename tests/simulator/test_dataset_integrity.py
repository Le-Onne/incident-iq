from datetime import timedelta

import pytest

from simulator import SCENARIOS, get_scenario
from simulator.models import SpanStatus
from simulator.services.catalog import ALL_COMPONENTS, METRIC_PROFILES

SCENARIO_IDS = sorted(SCENARIOS)


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_logs_sorted_unique_and_in_window(generated, scenario_id):
    ds, _ = generated(scenario_id)
    ids = [log.id for log in ds.logs]
    assert len(ids) == len(set(ids))
    stamps = [log.timestamp for log in ds.logs]
    assert stamps == sorted(stamps)
    assert ds.window.start <= stamps[0] and stamps[-1] < ds.window.end
    assert {log.service for log in ds.logs} <= set(ALL_COMPONENTS)


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_every_component_has_full_metric_series(generated, scenario_id):
    ds, _ = generated(scenario_id)
    scenario = get_scenario(scenario_id)
    expected = {f"{svc}:{p.name}" for svc in ALL_COMPONENTS for p in METRIC_PROFILES[svc]}
    assert {m.id for m in ds.metrics} == expected
    for m in ds.metrics:
        assert len(m.points) == scenario.duration_minutes
        assert all(p.value >= 0 for p in m.points)
        if m.unit == "percent":
            assert all(p.value <= 100 for p in m.points), m.id


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_trace_spans_are_well_formed(generated, scenario_id):
    ds, _ = generated(scenario_id)
    assert len({t.trace_id for t in ds.traces}) == len(ds.traces)
    for trace in ds.traces:
        by_id = {s.span_id: s for s in trace.spans}
        roots = [s for s in trace.spans if s.parent_span_id is None]
        assert len(roots) == 1
        for span in trace.spans:
            assert span.service in ALL_COMPONENTS
            assert "service.version" in span.attributes
            if span.parent_span_id is None:
                continue
            parent = by_id[span.parent_span_id]
            assert parent.start <= span.start
            span_end = span.start + timedelta(milliseconds=span.duration_ms)
            parent_end = parent.start + timedelta(milliseconds=parent.duration_ms)
            assert span_end <= parent_end + timedelta(milliseconds=1)
            if span.status == SpanStatus.ERROR:
                assert parent.status == SpanStatus.ERROR, "errors must propagate to the caller"
        assert trace.status == roots[0].status


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_log_versions_match_deployment_history(generated, scenario_id):
    ds, _ = generated(scenario_id)
    for dep in ds.deployments:
        if not (ds.window.start <= dep.timestamp < ds.window.end):
            continue
        for log in ds.logs:
            if log.service != dep.service:
                continue
            if log.timestamp >= dep.timestamp:
                assert log.version == dep.version
            else:
                assert log.version == dep.previous_version


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_deployment_history_is_a_consistent_chain(generated, scenario_id):
    ds, _ = generated(scenario_id)
    last: dict[str, str] = {}
    for dep in sorted(ds.deployments, key=lambda d: d.timestamp):
        if dep.service in last:
            assert dep.previous_version == last[dep.service]
        last[dep.service] = dep.version


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_dependency_graph_references_known_components(generated, scenario_id):
    ds, _ = generated(scenario_id)
    names = {c.name for c in ds.topology.components}
    assert names == set(ALL_COMPONENTS)
    for d in ds.topology.dependencies:
        assert d.source in names and d.target in names
