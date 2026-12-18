"""get_deployments on both scenarios, read from the relational store."""

from simulator import get_scenario

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def test_only_order_service_deployed_in_db_window(tools_for, generated):
    ds, truth = generated(DB)
    out = tools_for(DB)["get_deployments"](start=ds.window.start, reference_time=get_scenario(DB).onset)
    assert [d.id for d in out.deployments] == truth.signal("order_service_deploy").record_ids
    d = out.deployments[0]
    assert (d.service, d.previous_version, d.version) == ("order-service", "3.8.0", "3.9.0")
    assert d.minutes_before_reference == 9.0


def test_regression_window_shows_bad_deploy_and_distractor(tools_for):
    s = get_scenario(DEPLOY)
    out = tools_for(DEPLOY)["get_deployments"](start=s.start, reference_time=s.onset)
    by_id = {d.id: d for d in out.deployments}
    assert list(by_id) == ["deploy-inventory-service-2.4.0", "deploy-payment-service-5.2.1"]  # newest first
    bad = by_id["deploy-inventory-service-2.4.0"]
    assert (bad.previous_version, bad.minutes_before_reference) == ("2.3.7", 0.0)
    assert "bundle" in bad.change_summary.lower()
    assert by_id["deploy-payment-service-5.2.1"].minutes_before_reference == 20.0


def test_history_reaches_back_a_week_newest_first(tools_for, generated):
    ds, _ = generated(DB)
    out = tools_for(DB)["get_deployments"](limit=200)
    assert out.total_matches == len(ds.deployments) and not out.truncated
    stamps = [d.timestamp for d in out.deployments]
    assert stamps == sorted(stamps, reverse=True)
    assert (ds.window.start - stamps[-1]).days >= 1
    assert all(d.minutes_before_reference is None for d in out.deployments)


def test_service_filter_and_limit(tools_for):
    tools = tools_for(DEPLOY)
    inv = tools["get_deployments"](service="inventory-service")
    assert inv.deployments[0].version == "2.4.0"
    assert {d.service for d in inv.deployments} == {"inventory-service"}
    one = tools["get_deployments"](limit=1)
    assert one.returned == 1 and one.truncated
    assert not tools["get_deployments"].invoke({"service": "billing-service"}).ok
