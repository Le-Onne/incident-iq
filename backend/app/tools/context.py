"""Everything a tool needs to answer questions about one incident."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from backend.app.database import IncidentRepository
from backend.app.services.telemetry import TelemetryStore
from backend.app.tools.base import ToolError
from simulator.models import Topology


@dataclass
class ToolContext:
    telemetry: TelemetryStore
    repository: IncidentRepository
    dataset_id: str = field(default="")

    def __post_init__(self) -> None:
        self.dataset_id = self.dataset_id or self.telemetry.dataset_id
        if self.dataset_id != self.telemetry.dataset_id:
            raise ValueError("telemetry and dataset_id refer to different datasets")
        self.repository.require_dataset(self.dataset_id)

    @cached_property
    def topology(self) -> Topology:
        return self.repository.get_topology(self.dataset_id)

    @cached_property
    def known_services(self) -> list[str]:
        return sorted(c.name for c in self.topology.components)

    def require_service(self, service: str) -> str:
        name = service.strip().lower()
        if name not in self.known_services:
            raise ToolError(f"unknown service {service!r}; known services: {', '.join(self.known_services)}")
        return name
