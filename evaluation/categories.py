"""Root-cause categories and how free-text categories are matched to them."""

from __future__ import annotations

import re

from backend.app.agents.schemas import ROOT_CAUSE_CATEGORIES as CATEGORIES  # noqa: E402

# Common synonyms a model might use. Anything else is compared after normalising.
ALIASES = {
    "connection_pool_exhaustion": "database_connection_exhaustion",
    "db_connection_exhaustion": "database_connection_exhaustion",
    "db_pool_exhaustion": "database_connection_exhaustion",
    "pool_exhaustion": "database_connection_exhaustion",
    "database_overload": "database_server_overload",
    "db_overload": "database_server_overload",
    "bad_deploy": "deployment_regression",
    "bad_deployment": "deployment_regression",
    "deploy_regression": "deployment_regression",
    "regression": "deployment_regression",
    "downstream_latency": "downstream_dependency_latency",
    "dependency_latency": "downstream_dependency_latency",
    "third_party_latency": "downstream_dependency_latency",
    "external_dependency_latency": "downstream_dependency_latency",
    "memory_leak": "resource_exhaustion",
    "memory_exhaustion": "resource_exhaustion",
    "oom": "resource_exhaustion",
    "out_of_memory": "resource_exhaustion",
    "queue_buildup": "queue_backlog",
    "consumer_lag": "queue_backlog",
    "poison_message": "queue_backlog",
    "network_partition": "network_failure",
    "network_issue": "network_failure",
    "load_spike": "traffic_spike",
    "config_error": "configuration_error",
    "misconfiguration": "configuration_error",
}


def normalise(category: str | None) -> str | None:
    if not category:
        return None
    key = re.sub(r"[^a-z0-9]+", "_", category.strip().lower()).strip("_")
    return ALIASES.get(key, key)
