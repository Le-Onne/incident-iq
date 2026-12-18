"""Incident scenario registry."""

from simulator.incidents.base import Scenario
from simulator.incidents.db_connection_exhaustion import DbConnectionExhaustion
from simulator.incidents.deployment_regression import DeploymentRegression

SCENARIOS: dict[str, type[Scenario]] = {
    cls.scenario_id: cls for cls in (DbConnectionExhaustion, DeploymentRegression)
}


def get_scenario(scenario_id: str) -> Scenario:
    try:
        return SCENARIOS[scenario_id]()
    except KeyError:
        raise KeyError(f"unknown scenario {scenario_id!r}; known: {sorted(SCENARIOS)}") from None


__all__ = ["SCENARIOS", "Scenario", "get_scenario"]
