"""IncidentIQ telemetry simulator.

Generates deterministic logs, metrics, traces and deployment records for a
simulated e-commerce platform, with injected incidents and labelled ground truth.
"""

from simulator.generator import generate
from simulator.incidents import ALL_SCENARIOS, SCENARIOS, VARIANTS, get_scenario

__all__ = ["generate", "ALL_SCENARIOS", "SCENARIOS", "VARIANTS", "get_scenario"]
