"""get_incident_history on both scenarios: only the past is visible."""

from simulator import get_scenario

DB = "db_connection_exhaustion_001"
DEPLOY = "deployment_regression_001"


def test_current_and_future_incidents_are_hidden(tools_for):
    s = get_scenario(DB)
    out = tools_for(DB)["get_incident_history"](limit=50)
    assert out.before == s.start
    assert all(i.started_at < s.start for i in out.incidents)
    assert "INC-2026-0310-01" not in {i.id for i in out.incidents}
    assert [i.started_at for i in out.incidents] == sorted((i.started_at for i in out.incidents), reverse=True)


def test_earlier_scenario_is_history_for_a_later_one(tools_for):
    out = tools_for(DEPLOY)["get_incident_history"](service="payment-service")
    assert out.incidents[0].id == "INC-2026-0310-01"
    assert out.incidents[0].root_cause_category == "database_connection_exhaustion"


def test_service_filter_includes_related_services(tools_for):
    out = tools_for(DB)["get_incident_history"](service="api-gateway", limit=50)
    ids = {i.id for i in out.incidents}
    assert "INC-2026-0115-01" in ids  # root cause in api-gateway
    assert "INC-2025-0611-02" in ids  # api-gateway only related
    assert all(i.service == "api-gateway" or "api-gateway" in i.related_services for i in out.incidents)


def test_query_and_category_filters(tools_for):
    tool = tools_for(DEPLOY)["get_incident_history"]
    rollbacks = tool(query="rolled back")
    assert rollbacks.total_matches >= 2
    assert all("rolled back" in i.resolution.lower() for i in rollbacks.incidents)
    regressions = tool(category="deployment_regression", service="inventory-service")
    assert [i.id for i in regressions.incidents] == ["INC-2025-1212-01"]
    assert tool(query="no-such-term-anywhere").total_matches == 0
    assert tool(limit=1).returned == 1
