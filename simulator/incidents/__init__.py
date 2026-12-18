"""Incident scenario registry."""

from simulator.incidents.base import Scenario
from simulator.incidents.db_connection_exhaustion import DbConnectionExhaustion
from simulator.incidents.deployment_regression import DeploymentRegression
from simulator.incidents.downstream_latency import DownstreamLatency
from simulator.incidents.network_failure import NetworkFailure
from simulator.incidents.queue_backlog import QueueBacklog
from simulator.incidents.resource_exhaustion import ResourceExhaustion

SCENARIOS: dict[str, type[Scenario]] = {
    cls.scenario_id: cls
    for cls in (DbConnectionExhaustion, DeploymentRegression, DownstreamLatency, ResourceExhaustion, QueueBacklog,
                NetworkFailure)
}


# Imported after SCENARIOS: variants subclass the core scenarios.
from simulator.incidents.variants import VARIANTS  # noqa: E402

# The six core scenarios plus 30 evaluation variants (Phase 6).
ALL_SCENARIOS: dict[str, type[Scenario]] = {**SCENARIOS, **VARIANTS}


def get_scenario(scenario_id: str) -> Scenario:
    try:
        return ALL_SCENARIOS[scenario_id]()
    except KeyError:
        raise KeyError(f"unknown scenario {scenario_id!r}; known: {sorted(ALL_SCENARIOS)}") from None


__all__ = ["ALL_SCENARIOS", "SCENARIOS", "VARIANTS", "Scenario", "get_scenario"]
